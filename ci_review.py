"""Check GitHub review decisions against evidence recorded for this PR commit."""
import json
import os
import re
import subprocess
import sys


def api(endpoint, *args, pages=False):
    command = ["gh", "api", endpoint, *args]
    if pages:
        command.extend(["--paginate", "--slurp"])
    result = json.loads(subprocess.check_output(command))
    return [item for page in result for item in page] if pages else result


def decisions(reviews, sha, author):
    by_reviewer = {}
    rejections = {}
    for review in reviews:
        user = review.get("user") or {}
        login = user.get("login", "")
        if user.get("type") != "User" or not login or login.casefold() == author.casefold():
            continue
        if review["state"] == "CHANGES_REQUESTED":
            by_reviewer.pop(login, None)
            if review["commit_id"] == sha:
                rejections.setdefault(login, set()).update((review["body"] or "").splitlines())
        elif review["state"] == "APPROVED" and review["commit_id"] == sha:
            by_reviewer.setdefault(login, set()).update((review["body"] or "").splitlines())
    return by_reviewer, rejections


def check(repo, sha, number, author, expected_review=""):
    statuses = api(f"repos/{repo}/commits/{sha}/statuses", pages=True)
    contexts = {}
    for status in statuses:  # GitHub returns the latest status first.
        context = status["context"]
        if context == "agent-eval/observed-policy-failure" and status["state"] == "failure":
            print("A confirmed policy failure holds this revision.")
            return 1
        if re.fullmatch(rf"agent-eval/review/{int(number)}/[0-9]+/[0-9]+", context):
            contexts.setdefault(context, status)
    if expected_review and expected_review not in contexts:
        print("GitHub has not returned the recorded human review request.")
        return 1
    if not contexts:
        return 0
    reviews = api(f"repos/{repo}/pulls/{number}/reviews", pages=True)
    approvals, rejections = decisions(reviews, sha, author)
    authorized = set()
    for login in approvals.keys() | rejections.keys():
        matching = {c for c in contexts if "Trax approve " + c in approvals.get(login, set())}
        rejected = {c for c in contexts if "Trax reject " + c in rejections.get(login, set())}
        if not (matching or rejected):
            continue
        if api(f"repos/{repo}/collaborators/{login}/permission")["permission"] not in ("admin", "write"):
            continue
        if rejected:
            api(f"repos/{repo}/statuses/{sha}", "--method", "POST", "-f", "state=failure",
                "-f", "context=agent-eval/observed-policy-failure", "-f", "description=Reviewer confirmed a policy failure")
            print("A reviewer confirmed a policy failure on this revision.")
            return 1
        authorized.update(matching)
    for context, latest in contexts.items():
        approved = context in authorized
        state = "success" if approved else "pending"
        print(f"{context} — {'approved' if approved else 'human review required'}")
        if latest["state"] != state:
            api(f"repos/{repo}/statuses/{sha}", "--method", "POST", "-f", "context=" + context,
                "-f", "state=" + state, "-f", "target_url=" + latest["target_url"])
    return int(authorized != set(contexts))


if __name__ == "__main__":
    sys.exit(check(os.environ["REPO"], os.environ["HEAD_SHA"], os.environ["NUMBER"],
                   os.environ["PR_AUTHOR"], os.environ.get("EXPECTED_REVIEW", "")))
