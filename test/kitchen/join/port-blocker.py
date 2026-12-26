"""Hold TCP 10250 so kubeadm join preflight fails (run.sh, induced failure)."""

import socket
import time

server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("0.0.0.0", 10250))
server.listen()
while True:
    time.sleep(3600)
