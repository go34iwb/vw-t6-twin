CREATE TABLE IF NOT EXISTS telemetry (
  ts timestamptz NOT NULL,
  source text NOT NULL CHECK (source IN ('gps','synthetic','obd')),
  rpm real, speed_kmh real, coolant_c real, battery_v real, fuel_pct real,
  lat double precision, lon double precision, alt_m real,
  received_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source, ts)
);

CREATE TABLE IF NOT EXISTS diagnostics (
  ts timestamptz NOT NULL,
  source text NOT NULL,
  status text NOT NULL CHECK (status IN ('ok','unavailable','error')),
  mil boolean, codes jsonb, error text,
  PRIMARY KEY (source, ts)
);

CREATE TABLE IF NOT EXISTS ingest_state (
  table_name text PRIMARY KEY,
  last_rowid bigint NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);
