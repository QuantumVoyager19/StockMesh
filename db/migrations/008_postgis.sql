CREATE EXTENSION IF NOT EXISTS postgis;
CREATE INDEX IF NOT EXISTS ix_shops_geography ON shops USING GIST (
    (CASE WHEN latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180
      THEN ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)::geography END)
);
