"""errors.py — The one exception type MealAgent's logic functions raise."""


class MealAgentError(Exception):
    """An expected failure, with a message fit to show the user.

    The CLIs print it and exit 1; app.py returns it to the page. `detail`
    holds bulky debugging output (e.g. the raw model response).
    """

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail
