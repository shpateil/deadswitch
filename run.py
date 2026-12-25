import os
import sys

from deadswitch.app import create_app


def main():
    port = int(os.environ.get("PORT", "8150"))
    host = os.environ.get("HOST", "127.0.0.1")
    app = create_app({"SCHEDULER": True})
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
