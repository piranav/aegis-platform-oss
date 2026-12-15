# Invite-only signup

With `AEGIS_SIGNUP_MODE=invite` (the default), creating a new organization requires a
signup code. People joining an existing organization use that organization's emailed
invitation and never need a code. Set `AEGIS_SIGNUP_MODE=open` to let anyone sign up.

Platform administrators (`AEGIS_PLATFORM_ADMIN_EMAILS`, comma-separated) issue codes in the
dashboard under **Administration → Invite codes**, or on the server:

```sh
python -m scripts.signup_codes create --email founder@company.com   # one use, that email only
python -m scripts.signup_codes create --email founder@company.com --send   # email it instead of printing
python -m scripts.signup_codes create --uses 25 --days 30 --label "Launch forum"
python -m scripts.signup_codes list
python -m scripts.signup_codes revoke AEG-7K2M
```

A code locked to an email is emailed to that address with a link that fills it in
(`/signup?code=…`). Codes look like `AEG-7K2M-Q4XD-9HTP` (about 59 random bits, no easily
confused characters); case, spaces, and dashes don't matter when typing them. Only a hash is
stored, so the full code is shown once, when it's created.

A code stops working when it's revoked, expires (14 days by default), or reaches its use
limit. Restarting an unfinished signup with the same email doesn't use a code up twice.
Every rejection returns the same message, and signup endpoints are rate limited per address,
so codes can't be probed.

Locally, put both settings in `.local/deploy/platform.env` and restart with `./aegis-local`.

In production the first platform admin's code comes from the server (`bin/aegis signup-code
create --email you@company.com --send`); see [production deployment](PRODUCTION_DEPLOYMENT.md#8-first-administrator-invite-only-signup).
