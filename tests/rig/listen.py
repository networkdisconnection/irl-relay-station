"""替身：在指定的位址和埠等人連進來。連得到就代表那條路是通的。<位址:埠:大小> 會另外送那麼多資料再關掉。"""
import socket
import sys
import threading


def send(c, size):
    with c:
        c.sendall(bytes(int(size)))


def serve(ip, port, size=0):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((ip, int(port)))
    s.listen(50)
    while True:
        c, _ = s.accept()
        threading.Thread(target=send, args=(c, size), daemon=True).start()


for a in sys.argv[1:]:
    threading.Thread(target=serve, args=a.split(':'), daemon=True).start()
threading.Event().wait()
