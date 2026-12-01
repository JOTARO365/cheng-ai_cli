"""AI provider connections used by the whole system.

An administrator saves a key or a local server address once; every feature then
uses the active provider.  Subscription sign-ins (ChatGPT, Claude CLI) are for
the owner only, as a trial.

catalogue.py  which providers exist and what each needs
client.py     the HTTP calls (list models, one question)
service.py    saved settings, who may do what
"""
