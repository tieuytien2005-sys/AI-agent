"""
Script nạp các tài khoản người dùng kiểm thử (ADMIN, MANAGER, PURCHASER, VIEWER) và dữ liệu mẫu vào PostgreSQL.
Dùng trong môi trường Local Dev và GitHub Actions CI/CD.
"""
import os
import sys
import bcrypt
import psycopg


def get_bcrypt_hash(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def seed_users(dsn: str):
    users = [
        ("admin@poc.local", "Admin User", get_bcrypt_hash("admin123"), "ADMIN", True),
        ("manager@poc.local", "Manager User", get_bcrypt_hash("manager123"), "MANAGER", True),
        ("purchaser@poc.local", "Purchaser User", get_bcrypt_hash("purchaser123"), "PURCHASER", True),
        ("viewer@poc.local", "Viewer User", get_bcrypt_hash("viewer123"), "VIEWER", True),
        ("system@poc.local", "System Disabled", get_bcrypt_hash("system123"), "ADMIN", False),
    ]

    print("Connecting to database to seed test users...")
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            for email, name, pw_hash, role, active in users:
                cur.execute(
                    """
                    INSERT INTO users (email, full_name, password_hash, role, is_active)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (email) DO UPDATE
                    SET full_name = EXCLUDED.full_name,
                        password_hash = EXCLUDED.password_hash,
                        role = EXCLUDED.role,
                        is_active = EXCLUDED.is_active;
                    """,
                    (email, name, pw_hash, role, active),
                )

            # Khởi tạo lần chạy legacy #13 (không có mean) khi DB trống để phục vụ test tương thích ngược
            cur.execute("SELECT COUNT(*) FROM forecast_runs;")
            if cur.fetchone()[0] == 0:
                cur.execute(
                    """
                    INSERT INTO forecast_runs (id, model_name, model_version, trained_until, horizon_days, metrics, params, is_valid)
                    VALUES (13, 'lightgbm_global', 'v1.0-full', '2016-05-22', 28,
                            '{"metrics_source": "benchmark", "metrics_model_trained_until": "2016-03-27", "wape_overall": 0.5540, "rmsse_overall": 0.6996}'::jsonb,
                            '{"horizon": 28}'::jsonb, TRUE);
                    """
                )
                cur.execute(
                    "SELECT setval(pg_get_serial_sequence('forecast_runs', 'id'), 15);"
                )
                cur.execute(
                    """
                    INSERT INTO demand_forecasts (run_id, product_id, location_id, forecast_date, p10, p50, p90)
                    SELECT 13, il.product_id, il.location_id, d::date, 1.0, 3.0, 6.0
                    FROM inventory_levels il
                    CROSS JOIN generate_series(DATE '2016-05-23', DATE '2016-06-19', INTERVAL '1 day') AS d
                    ON CONFLICT (run_id, product_id, location_id, forecast_date) DO NOTHING;
                    """
                )
                print("Seed legacy forecast_run #13 created.")

        conn.commit()
    print("Seed users created/updated successfully.")


if __name__ == "__main__":
    db_url = os.getenv("DATABASE_URL", "postgresql://app:postgreSQL123@localhost:5432/procurement")
    if db_url.startswith("postgresql+psycopg://"):
        db_url = db_url.replace("postgresql+psycopg://", "postgresql://", 1)
    seed_users(db_url)
