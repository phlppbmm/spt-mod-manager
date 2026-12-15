"""A W3C WebDriver client for the few commands the desktop tests need.

It talks to WebKitWebDriver directly. tauri-driver would only forward the same
requests under another capability name, so it is left out.
"""

import base64
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Final

from blackbox.errors import HarnessError
from blackbox.json_values import Json, as_list, as_object

ELEMENT_KEY: Final = "element-6066-11e4-a52e-4f735466cecf"
COMMAND_TIMEOUT: Final = 60.0
WAIT_TIMEOUT: Final = 30.0
POLL_INTERVAL: Final = 0.05

# The page re-renders between finding an element and using it, so these answers
# mean "look again", not "the app is broken".
_TRANSIENT_ERRORS: Final = frozenset(
    {
        "stale element reference",
        "no such element",
        "element not interactable",
        "element click intercepted",
    }
)


class WebDriverError(HarnessError):
    """A WebDriver command failed; ``code`` is the W3C error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class WaitTimeout(HarnessError):
    """The page did not reach an expected state in time."""


def request(method: str, url: str, body: dict[str, Json] | None = None) -> Json:
    """Send one WebDriver command and return the ``value`` of its answer."""
    data = None if body is None else json.dumps(body).encode()
    command = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(command, timeout=COMMAND_TIMEOUT) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        failure = json.load(error)["value"]
        raise WebDriverError(failure["error"], failure["message"]) from error
    value: Json = answer["value"]
    return value


class Page:
    """The web view of a running app, addressed by XPath."""

    def __init__(self, driver_url: str, binary: str) -> None:
        options: Json = {"binary": binary, "args": []}
        capabilities: dict[str, Json] = {
            "capabilities": {"alwaysMatch": {"webkitgtk:browserOptions": options}},
        }
        created = as_object(request("POST", f"{driver_url}/session", capabilities))
        self._session = f"{driver_url}/session/{created['sessionId']}"

    def quit(self) -> None:
        """End the session, which closes the app."""
        request("DELETE", self._session)

    def screenshot(self) -> bytes:
        """Return a PNG image of the page."""
        return base64.b64decode(str(request("GET", f"{self._session}/screenshot")))

    def texts(self, xpath: str) -> list[str]:
        """Return the rendered text of every element matching ``xpath`` right now."""
        script = (
            "const found = document.evaluate(arguments[0], document, null, 7, null);"
            "return Array.from({length: found.snapshotLength}, (_, i) => found.snapshotItem(i).innerText.trim());"
        )
        value = request("POST", f"{self._session}/execute/sync", {"script": script, "args": [xpath]})
        return [str(text) for text in as_list(value)]

    def wait_until(self, condition: Callable[[], bool], expectation: str) -> None:
        """Wait until ``condition`` holds; the timeout names the ``expectation`` and the page text."""
        deadline = time.monotonic() + WAIT_TIMEOUT
        while not condition():
            if time.monotonic() > deadline:
                raise WaitTimeout(f"{expectation}; the page shows:\n{self.texts('//body')}")
            time.sleep(POLL_INTERVAL)

    def wait_for(self, xpath: str) -> str:
        """Wait until an element matches ``xpath`` and return the text of the first one."""
        found: list[str] = []

        def present() -> bool:
            found[:] = self.texts(xpath)
            return bool(found)

        self.wait_until(present, f"nothing matches {xpath}")
        return found[0]

    def click(self, xpath: str) -> None:
        """Click the element at ``xpath`` as soon as it accepts clicks."""
        self._interact(xpath, "click", {})

    def type_into(self, xpath: str, text: str) -> None:
        """Type ``text`` into the field at ``xpath`` with real key events."""
        self._interact(xpath, "value", {"text": text})

    def _interact(self, xpath: str, action: str, body: dict[str, Json]) -> None:
        def accepted() -> bool:
            try:
                found = as_object(request("POST", f"{self._session}/element", {"using": "xpath", "value": xpath}))
                request("POST", f"{self._session}/element/{found[ELEMENT_KEY]}/{action}", body)
            except WebDriverError as error:
                if error.code in _TRANSIENT_ERRORS:
                    return False
                raise
            return True

        self.wait_until(accepted, f"cannot {action} {xpath}")
