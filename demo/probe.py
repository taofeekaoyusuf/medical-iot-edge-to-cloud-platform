"""Process liveness for workers, HTTP readiness for servers."""

import socket
import sys
from pathlib import Path
from urllib.request import urlopen

target = sys.argv[1]
if target == "worker":
    if not any(
        b"medical_iot." in path.read_bytes()
        for path in Path("/proc").glob("[0-9]*/cmdline")
        if path.exists()
    ):
        sys.exit(1)
elif "/" in target:
    with urlopen("http://127.0.0.1:" + target, timeout=20) as response:
        sys.exit(response.status != 200)
else:
    socket.create_connection(("127.0.0.1", int(target)), timeout=3).close()
