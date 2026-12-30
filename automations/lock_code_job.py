"""
Run every 10 minutes by deploy/sds-lock-code.timer:

    venv/bin/python -m automations.lock_code_job

Makes and emails the Monday Mac lock code when it is due (lock_codes.py).
"""
from automations import lock_codes

if __name__ == "__main__":
    line = lock_codes.run_due()
    if line:
        print(line)
