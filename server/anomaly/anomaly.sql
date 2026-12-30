-- Tables for the anomaly detection. Safe to run repeatedly.
CREATE TABLE IF NOT EXISTS anomaly_model (
  id serial PRIMARY KEY,
  source text NOT NULL,
  trained_at timestamptz NOT NULL DEFAULT now(),
  data_from timestamptz NOT NULL,
  data_to timestamptz NOT NULL,
  hours real NOT NULL,
  active boolean NOT NULL DEFAULT false,
  params jsonb NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS anomaly_model_one_active ON anomaly_model (source) WHERE active;

CREATE TABLE IF NOT EXISTS anomaly (
  ts timestamptz NOT NULL,
  source text NOT NULL,
  signal text NOT NULL,
  score real NOT NULL,        -- 1.0 = threshold
  actual real NOT NULL,
  expected real NOT NULL,
  alarm boolean NOT NULL,     -- at least 6 of the last 10 windows above 1.0
  model_id integer NOT NULL REFERENCES anomaly_model(id),
  PRIMARY KEY (source, signal, ts)
);
