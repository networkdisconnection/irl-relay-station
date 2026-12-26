"""寄信伺服器的替身：跟真的一樣，要先加密（STARTTLS）再登入才能寄。收到的信放在 letters，不會寄出去。

fresh.sh 會單獨跑它：post.py <主機名稱> <寄件的地址> <權杖> <放憑證的檔案>。
"""
import asyncio
import base64
import datetime
import email
import email.policy
import re
import ssl
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

_made = {}


def certificate(host='localhost'):
    """(伺服器用的, 寄信的那一邊用的, 憑證)。自己簽的，只認這個名稱。做一次就好。"""
    if host not in _made:
        key, name, t = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]), datetime.datetime.now(datetime.UTC)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
                .not_valid_before(t - datetime.timedelta(days=1)).not_valid_after(t + datetime.timedelta(days=2))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False)
                .add_extension(x509.BasicConstraints(True, None), True).sign(key, hashes.SHA256()))
        pem = cert.public_bytes(serialization.Encoding.PEM)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.NamedTemporaryFile() as f:
            f.write(pem + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            f.flush()
            server.load_cert_chain(f.name)
        _made[host] = server, ssl.create_default_context(cadata=pem.decode()), pem.decode()
    return _made[host]


class PostOffice:
    def __init__(self, user, token, host='localhost'):
        self.user, self.token, self.host = user, token, host
        self.letters, self.tokens = [], []       # 收到的信；有人拿來登入的權杖
        self.plain, self.nobody, self.busy, self.closed, self.rude = False, set(), set(), False, ''      # 不會加密；沒有這些收件人；這些收件人晚一點才收；不收信；道別時不好好說

    async def start(self, address='127.0.0.1', port=0):
        self._server = await asyncio.start_server(self._talk, address, port)
        return self._server.sockets[0].getsockname()[1]

    async def stop(self):
        self._server.close()
        await self._server.wait_closed()

    def to(self, address):
        return [m for m in self.letters if m['To'] == address]

    def code(self, address):
        """最後一封寄到這個地址的驗證碼。"""
        found = [re.search(r'(?m)^\d{6}$', m.get_body(('plain',)).get_content()) for m in self.to(address)]
        return found[-1][0] if found and found[-1] else ''

    async def _talk(self, r, w):
        secure = inside = False

        async def say(*lines):
            w.write(b''.join(f'{line}\r\n'.encode() for line in lines))
            await w.drain()
        try:
            await say('220 localhost ESMTP')
            while line := (await r.readline()).decode().strip():
                word, _, rest = line.partition(' ')
                match word.upper():
                    case 'EHLO':
                        await say('250-localhost', '250 AUTH PLAIN LOGIN' if secure else '250 SIZE 1000000' if self.plain else '250 STARTTLS')
                    case 'STARTTLS':
                        await say('220 go ahead')
                        await w.start_tls(certificate(self.host)[0])
                        secure = True
                    case 'AUTH':
                        how, first = rest.split()
                        if how == 'PLAIN':
                            _, user, token = base64.b64decode(first).decode().split('\0')
                        else:                     # LOGIN：帳號和權杖分兩次送。PLAIN 沒過的話，smtplib 會再用這種試一次
                            await say('334 UGFzc3dvcmQ6')
                            user, token = base64.b64decode(first).decode(), base64.b64decode(await r.readline()).decode()
                        self.tokens.append(token)
                        inside = secure and (user, token) == (self.user, self.token)
                        await say('235 welcome' if inside else f'535 {user} is not allowed')
                    case 'MAIL':
                        await say('250 ok' if inside and not self.closed else '451 try again later')
                    case 'RCPT':
                        who = rest.partition('<')[2].partition('>')[0]
                        await say(f'550 no such user {who}' if who in self.nobody else f'450 {who} is busy' if who in self.busy else '250 ok')
                    case 'DATA':
                        await say('354 go')
                        data = (await r.readuntil(b'\r\n.\r\n'))[:-3].replace(b'\r\n..', b'\r\n.')
                        self.letters.append(email.message_from_bytes(data, policy=email.policy.default))
                        await say('250 sent')
                    case 'QUIT':
                        if self.rude != 'gone':
                            await say(self.rude or '221 bye')
                        break
                    case _:
                        await say('250 ok')
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError):
            pass
        finally:
            w.close()


async def alone(host, user, token, ca):
    """每收到一封，印出收件人和主旨。ca：原本認得的憑證，再加上這一張。"""
    office = PostOffice(user, token, host)
    with open('/etc/ssl/certs/ca-certificates.crt', encoding='utf-8') as had, open(ca, 'w', encoding='utf-8') as f:
        f.write(had.read() + certificate(host)[2])
    await office.start('0.0.0.0', 587)
    print('ready', flush=True)
    while True:
        while office.letters:
            m = office.letters.pop(0)
            print(m['To'], m['Subject'], flush=True)
        await asyncio.sleep(.2)


if __name__ == '__main__':
    asyncio.run(alone(*sys.argv[1:]))
