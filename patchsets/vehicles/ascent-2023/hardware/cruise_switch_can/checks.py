"""Result lines of the check scripts."""

from __future__ import annotations


class Report:
    """Prints one line for each result and remembers the errors."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def check(self, good: bool, text: str, bad: str = "") -> None:
        """text: the result. bad: the text for an error, if it is different."""
        if not good:
            text = bad or text
            self.errors.append(text)
        print(f"  [{'PASS' if good else 'FAIL'}] {text}")

    def error(self, text: str) -> None:
        self.check(False, text)

    def no_problems(self, problems: list[str], text: str) -> None:
        """text: what is correct if there are no problems. It prints the first 10 problems."""
        self.check(not problems, text)
        for problem in problems[:10]:
            print(f"         {problem[:300]}")

    def end(self, title: str) -> int:
        """Print the number of errors. Return the exit code of the script."""
        print(f"\n=== {title}: {len(self.errors)} ERRORS ===")
        return 1 if self.errors else 0
