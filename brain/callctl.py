"""Client side of the voice-call service's control socket (the server side is `listen_commands` in call.py)."""
import socket

import config


def send(line, path=None):
    """Send one command line and return the service's one-line answer. Raises OSError if it is not running."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect(path or config.call_socket())
        s.sendall((line + "\n").encode("utf-8"))
        return s.recv(100).decode("utf-8", "replace").strip()
