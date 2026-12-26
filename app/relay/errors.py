"""拒絕一個要求。code 給前端換成繁體或簡體的文字，不含任何秘密。"""


class Refused(Exception):
    def __init__(self, code, status=400, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra
