"""Diagnostics safe for the console. Never interpolate platform output here."""


class Problem(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


def require(condition: object, code: str, message: str) -> None:
    if not condition:
        raise Problem(code, message)
