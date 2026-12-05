"""What the app refuses to do, said so the interface can say it in the user's language.

The core sends data, not English sentences, for anything the interface shows (as notes
carry `Note(code, message)`). An error the user sees carries a stable `code` and the
values its text needs (`params`); `str(error)` stays the English text, for the log, the
command line, and as the fallback where the interface has no words for the code. The
server adds `code` and `params` to the error it answers (app/server.py).
"""

from __future__ import annotations


class Refusal(RuntimeError):
    def __init__(self, message: str, code: str = "", /, **params: object) -> None:
        super().__init__(message)
        self.code = code
        self.params = {name: str(value) for name, value in params.items()}
