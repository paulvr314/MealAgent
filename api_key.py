"""
api_key.py — The user's Claude API key.

It's kept in .env in the data folder and in this process's environment. The
page can replace it but never read it back.
"""

import os
import re

import anthropic
from dotenv import load_dotenv, set_key

import paths
from errors import MealAgentError

NAME = "ANTHROPIC_API_KEY"
load_dotenv(paths.ENV_FILE)


def exists() -> bool:
    return bool(os.environ.get(NAME))


def client() -> anthropic.Anthropic:
    if not exists():
        raise MealAgentError("Claude isn't connected yet. Add your API key on the Preferences tab.")
    return anthropic.Anthropic()


def check(key) -> str:
    """The tidied key, if Claude accepts it. Listing models is free."""
    key = key.strip() if isinstance(key, str) else ""
    if not re.fullmatch(r"sk-ant-[A-Za-z0-9_-]{10,300}", key):
        raise MealAgentError("That doesn't look like a Claude API key. It should start with sk-ant-.")
    try:
        anthropic.Anthropic(api_key=key, timeout=15, max_retries=1).models.list(limit=1)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        raise MealAgentError("Claude didn't accept that key. Check that you copied all of it.") from e
    except anthropic.APIConnectionError as e:
        raise MealAgentError("Couldn't reach Claude to check the key. Check your internet connection.") from e
    except anthropic.APIStatusError as e:
        raise MealAgentError("Claude couldn't check the key just now. Try again in a minute.") from e
    return key


def save(key: str) -> None:
    """Store a key that check() returned."""
    set_key(paths.ENV_FILE, NAME, key, encoding="utf-8")
    os.environ[NAME] = key
