import os

os.environ.setdefault(
    "APP_DATABASE_URL",
    "mysql+pymysql://test_user:test_password@127.0.0.1:3306/remote_ops_test?charset=utf8mb4",
)
os.environ.setdefault("APP_AUTH_COOKIE_SECURE", "false")
