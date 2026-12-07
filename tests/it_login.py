"""Log a test client in to the IT Workspace as a real account."""
import users

USERNAME = "it-tester"


def login_it(s):
    """Use inside `with client.session_transaction() as s:`."""
    user = users.find_user(USERNAME)
    if not user:
        users.create_user(USERNAME, "IT Tester", "tester-password-1", "tests", must_change=False)
        user = users.find_user(USERNAME)
    s["is_admin"] = True
    s["user_id"] = user["id"]
    s["username"] = user["username"]
    s["user_full_name"] = user["full_name"]
    s["sv"] = user["session_version"]
