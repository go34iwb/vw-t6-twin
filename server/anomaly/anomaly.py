#!/usr/bin/env python3
"""Anomaly detection for the VW T6 twin: a small masked autoencoder (numpy only).

  anomaly.py status                 how much usable data there is, active model
  anomaly.py train --source obd     train on normal trips and activate the model
  anomaly.py score                  score new windows (run by the timer)

The network sees 30-second windows with the engine running. For each signal it
hides that signal and predicts it from all others. The score is the prediction
error divided by a threshold learned from normal trips it was not trained on.
Training is always a manual step: faults must not be learned as "normal".
"""
import argparse
import json
import logging
import os
import sys

import numpy as np
import psycopg2
from psycopg2.extras import execute_values

DSN = os.environ.get("TWIN_PG_DSN", "dbname=twin")
WINDOW_S = 30
MIN_ROWS = 3            # rows per window (OBD is polled every 5 s)
MIN_RPM = 300           # engine running
GAP_S = 120             # a longer gap starts a new engine run
RUN_CAP_MIN = 30
MIN_HOURS = 10
QUANTILE, MARGIN = 0.995, 1.3
HISTORY, NEEDED = 10, 6
# Signals used if the telemetry table has the column and it is filled often enough.
CANDIDATES = ("rpm", "speed_kmh", "coolant_c", "battery_v",
              "load_pct", "map_kpa", "maf_gs", "intake_c", "rail_kpa")
WITH_STD = {"rpm", "speed_kmh", "load_pct", "map_kpa", "maf_gs"}
MIN_SCALE = {"rpm": 20, "speed_kmh": 2, "coolant_c": 1, "battery_v": 0.1}
log = logging.getLogger("anomaly")


def table_signals(cur):
    cur.execute("SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'telemetry'")
    have = {r[0] for r in cur.fetchall()}
    return [s for s in CANDIDATES if s in have]


def load_windows(cur, source, signals, start=None, end=None):
    """Return window start (epoch), engine run time (min), means and std per signal."""
    cols = ", ".join(f"avg({s}), coalesce(stddev_samp({s}), 0)" for s in signals)
    cur.execute(
        f"SELECT floor(extract(epoch FROM ts) / {WINDOW_S})::bigint * {WINDOW_S} AS w, {cols} "
        "FROM telemetry WHERE source = %s AND rpm IS NOT NULL "
        "AND (%s::float8 IS NULL OR ts >= to_timestamp(%s::float8)) "
        "AND (%s::float8 IS NULL OR ts < to_timestamp(%s::float8)) "
        f"GROUP BY 1 HAVING count(*) >= {MIN_ROWS} AND min(rpm) > {MIN_RPM} ORDER BY 1",
        (source, start, start, end, end))
    raw = np.array([[np.nan if v is None else float(v) for v in r] for r in cur.fetchall()],
                   dtype=float).reshape(-1, 1 + 2 * len(signals))
    ts, mean, std = raw[:, 0], raw[:, 1::2], raw[:, 2::2]
    run, first = np.zeros(len(ts)), 0
    for i in range(len(ts)):
        if i and ts[i] - ts[i - 1] > GAP_S:
            first = i
        run[i] = min((ts[i] - ts[first]) / 60, RUN_CAP_MIN)
    return ts, run, mean, std


def features(run, mean, std, signals):
    """Feature matrix, and for each column the index of its signal (-1 = context)."""
    cols, owner = [run], [-1]
    for i, s in enumerate(signals):
        cols.append(mean[:, i])
        owner.append(i)
        if s in WITH_STD:
            cols.append(std[:, i])
            owner.append(i)
    return np.column_stack(cols), np.array(owner)


def forward(weights, x):
    acts = [x]
    for i, (w, b) in enumerate(weights):
        x = x @ w + b
        if i < len(weights) - 1:
            x = np.tanh(x)
        acts.append(x)
    return acts


def masked_input(z, owner, hidden):
    """hidden: boolean matrix rows x signals. Hidden inputs become 0 and are flagged."""
    hide = np.where(owner >= 0, hidden[:, np.maximum(owner, 0)], False)
    return np.hstack([np.where(hide, 0.0, z), hidden.astype(float)]), hide


def fit(z, owner, n_sig, z_val, seed=0, epochs=400, batch=64, lr=2e-3, patience=40):
    rng = np.random.default_rng(seed)
    sizes = [z.shape[1] + n_sig, 32, 8, 32, z.shape[1]]
    weights = [[rng.normal(0, np.sqrt(1 / a), (a, b)), np.zeros(b)] for a, b in zip(sizes, sizes[1:])]
    m = [[np.zeros_like(p) for p in w] for w in weights]
    v = [[np.zeros_like(p) for p in w] for w in weights]
    best, best_loss, bad, step = None, np.inf, 0, 0
    for _ in range(epochs):
        order = rng.permutation(len(z))
        for k in range(0, len(z), batch):
            t = z[order[k:k + batch]]
            hidden = np.zeros((len(t), n_sig), bool)
            hidden[np.arange(len(t)), rng.integers(0, n_sig, len(t))] = True
            x, _ = masked_input(t, owner, hidden)
            acts = forward(weights, x)
            grad = 2 * np.clip(acts[-1] - t, -3, 3) / t.size
            step += 1
            for i in range(len(weights) - 1, -1, -1):
                w, _b = weights[i]
                gw, gb = acts[i].T @ grad, grad.sum(0)
                if i:
                    grad = (grad @ w.T) * (1 - acts[i] ** 2)
                for j, g in enumerate((gw, gb)):
                    m[i][j] = 0.9 * m[i][j] + 0.1 * g
                    v[i][j] = 0.999 * v[i][j] + 0.001 * g * g
                    weights[i][j] = weights[i][j] - lr * (m[i][j] / (1 - 0.9 ** step)) / (
                        np.sqrt(v[i][j] / (1 - 0.999 ** step)) + 1e-8)
        loss = np.mean([np.minimum(e, 9).mean() for e in signal_errors(weights, z_val, owner, n_sig)[0]])
        if loss < best_loss - 1e-4:
            best, best_loss, bad = [[p.copy() for p in w] for w in weights], loss, 0
        else:
            bad += 1
            if bad >= patience:
                break
    return best


def signal_errors(weights, z, owner, n_sig):
    """Squared error of each hidden signal, and its predicted mean (standardised)."""
    errors, expected = [], []
    for s in range(n_sig):
        hidden = np.zeros((len(z), n_sig), bool)
        hidden[:, s] = True
        out = forward(weights, masked_input(z, owner, hidden)[0])[-1]
        mine = owner == s
        errors.append(((out[:, mine] - z[:, mine]) ** 2).mean(1))
        expected.append(out[:, np.flatnonzero(mine)[0]])
    return errors, expected


def cmd_train(cur, args):
    if args.source != "obd" and not args.test_data:
        sys.exit("Refusing to train on test data. Real trips have source 'obd'. "
                 "For a technical test only: --test-data")
    signals = table_signals(cur)
    ts, run, mean, std = load_windows(cur, args.source, signals, args.start, args.end)
    if len(ts):
        keep = [i for i in range(len(signals)) if np.isfinite(mean[:, i]).mean() >= 0.8]
        signals, mean, std = [signals[i] for i in keep], mean[:, keep], std[:, keep]
        ok = np.isfinite(mean).all(1)
        ts, run, mean, std = ts[ok], run[ok], mean[ok], std[ok]
    hours = len(ts) * WINDOW_S / 3600
    if hours < args.min_hours:
        sys.exit(f"Not enough data: {hours:.1f} h with the engine running, {args.min_hours} h needed.")
    x, owner = features(run, mean, std, signals)
    cut = int(len(x) * 0.8)     # the most recent 20 % decide the thresholds
    mu, sd = x[:cut].mean(0), x[:cut].std(0)
    floor = np.array([1.0 if o < 0 else MIN_SCALE.get(signals[o], 1e-3) for o in owner])
    sd = np.maximum(sd, floor)
    z = (x - mu) / sd
    weights = fit(z[:cut], owner, len(signals), z[cut:])
    errors, _ = signal_errors(weights, z[cut:], owner, len(signals))
    limits = [max(float(np.quantile(np.sqrt(e), QUANTILE)) * MARGIN, 0.05) for e in errors]
    params = {"signals": signals, "mu": mu.tolist(), "sd": sd.tolist(), "limits": limits,
              "weights": [[p.tolist() for p in w] for w in weights]}
    cur.execute("UPDATE anomaly_model SET active = false WHERE source = %s AND active", (args.source,))
    cur.execute("INSERT INTO anomaly_model (source, data_from, data_to, hours, active, params) "
                "VALUES (%s, to_timestamp(%s), to_timestamp(%s), %s, true, %s) RETURNING id",
                (args.source, float(ts[0]), float(ts[-1]) + WINDOW_S, hours, json.dumps(params)))
    log.info("model %s active: source=%s, %.1f h, signals=%s", cur.fetchone()[0], args.source,
             hours, ", ".join(signals))


def score_source(cur, model_id, source, data_to, params):
    signals = params["signals"]
    if not set(signals) <= set(table_signals(cur)):
        log.error("model %s needs columns that no longer exist: %s", model_id, signals)
        return 0
    cur.execute("SELECT extract(epoch FROM max(ts))::float8 FROM anomaly WHERE model_id = %s", (model_id,))
    last = cur.fetchone()[0]
    after = max(last, data_to - WINDOW_S) if last is not None else data_to - WINDOW_S
    cur.execute("SELECT extract(epoch FROM max(ts))::float8 FROM telemetry WHERE source = %s", (source,))
    newest = cur.fetchone()[0]
    if newest is None:
        return 0
    end = newest // WINDOW_S * WINDOW_S     # skip the window that is still filling
    # one hour of context for engine run time and alarm history
    ts, run, mean, std = load_windows(cur, source, signals, after - 3600, end)
    ok = np.isfinite(mean).all(1)
    ts, run, mean, std = ts[ok], run[ok], mean[ok], std[ok]
    if not len(ts) or ts[-1] <= after:
        return 0
    x, owner = features(run, mean, std, signals)
    mu, sd = np.array(params["mu"]), np.array(params["sd"])
    weights = [[np.array(p) for p in w] for w in params["weights"]]
    errors, expected = signal_errors(weights, (x - mu) / sd, owner, len(signals))
    rows, new = [], ts > after
    for s, name in enumerate(signals):
        col = int(np.flatnonzero(owner == s)[0])
        score = np.sqrt(errors[s]) / params["limits"][s]
        want = expected[s] * sd[col] + mu[col]
        high = np.concatenate([np.zeros(HISTORY - 1), score > 1])
        alarm = np.convolve(high, np.ones(HISTORY), "valid") >= NEEDED
        rows += [(float(ts[i]), source, name, float(score[i]), float(mean[i, s]), float(want[i]),
                  bool(alarm[i]), model_id) for i in np.flatnonzero(new)]
    execute_values(cur, "INSERT INTO anomaly (ts, source, signal, score, actual, expected, alarm, model_id) "
                   "VALUES %s ON CONFLICT (source, signal, ts) DO UPDATE SET score = EXCLUDED.score, "
                   "actual = EXCLUDED.actual, expected = EXCLUDED.expected, alarm = EXCLUDED.alarm, "
                   "model_id = EXCLUDED.model_id", rows,
                   template="(to_timestamp(%s), %s, %s, %s, %s, %s, %s, %s)", page_size=1000)
    return int(new.sum())


def cmd_score(cur, _args):
    cur.execute("SELECT id, source, extract(epoch FROM data_to)::float8, params FROM anomaly_model WHERE active")
    models = cur.fetchall()
    if not models:
        log.info("no trained model yet, nothing to do")
    for model_id, source, data_to, params in models:
        log.info("%s: %d new windows scored", source, score_source(cur, model_id, source, data_to, params))


def cmd_status(cur, _args):
    signals = table_signals(cur)
    for source in ("obd", "synthetic"):
        ts = load_windows(cur, source, signals)[0]
        note = f"{MIN_HOURS} h needed for training" if source == "obd" else "test data, not for training"
        print(f"{source:10} {len(ts) * WINDOW_S / 3600:6.1f} h with the engine running ({note})")
    cur.execute("SELECT id, source, trained_at, hours FROM anomaly_model WHERE active ORDER BY source")
    for row in cur.fetchall() or [None]:
        print("no active model" if row is None else
              f"active model {row[0]}: {row[1]}, trained {row[2]:%Y-%m-%d %H:%M}, {row[3]:.1f} h")


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    epoch = lambda s: __import__("datetime").datetime.fromisoformat(s).timestamp()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    train = sub.add_parser("train")
    train.add_argument("--source", choices=("obd", "synthetic"), default="obd")
    train.add_argument("--from", dest="start", type=epoch, help="e.g. 2027-02-01")
    train.add_argument("--to", dest="end", type=epoch)
    train.add_argument("--min-hours", type=float, default=MIN_HOURS)
    train.add_argument("--test-data", action="store_true", help="allow synthetic data, technical test only")
    sub.add_parser("score")
    sub.add_parser("status")
    args = parser.parse_args()
    pg = psycopg2.connect(DSN)
    try:
        with pg, pg.cursor() as cur:    # one transaction: all or nothing
            {"train": cmd_train, "score": cmd_score, "status": cmd_status}[args.cmd](cur, args)
    finally:
        pg.close()


if __name__ == "__main__":
    main()
