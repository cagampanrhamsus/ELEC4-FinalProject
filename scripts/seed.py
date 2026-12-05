import os
from db import init_db


if __name__ == "__main__":
    path = os.getenv("DATABASE_PATH", os.path.join(os.getcwd(), "data", "usage.db"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    init_db(path)
    print(f"Seed complete: {path}")
