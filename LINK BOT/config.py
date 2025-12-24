
import os

BOT_TOKEN = os.getenv("BOT_TOKEN", "8582705988:AAHo-qOm4fZ0ID140i4a8Nx0l-WJ31uY3_o")
OWNER_ID = int(os.getenv("OWNER_ID", "6811664913"))

DATA_DIR = "data"
EMPLOYEES_CSV = os.path.join(DATA_DIR, "employees.csv")
