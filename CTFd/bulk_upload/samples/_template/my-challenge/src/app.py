# Container challenges only: your app. It reads its flag from the FLAG env var.
import os

FLAG = os.environ.get("FLAG", "DeeCTF{local_test}")
