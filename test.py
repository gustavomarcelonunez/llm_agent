import duckdb

con = duckdb.connect()
con.execute("LOAD httpfs;")

settings = con.execute("""
    SELECT name, value
    FROM duckdb_settings()
    WHERE name LIKE '%http%'
       OR name LIKE '%s3%'
    ORDER BY name
""").fetchdf()

print(settings.to_string(index=False))