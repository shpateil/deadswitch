import os

from .app import create_app

__all__ = ["create_app"]


def run_prod_app():
    return create_app({"SCHEDULER": os.environ.get("DS_NO_SCHEDULER") != "1"})
