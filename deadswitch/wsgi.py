import os

from .app import create_app

app = create_app({"SCHEDULER": os.environ.get("DS_NO_SCHEDULER") != "1"})
