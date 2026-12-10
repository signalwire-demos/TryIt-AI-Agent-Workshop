# Exactly one web process: sessions, rate limits, connected-space credentials
# and the SSE streams live in process memory. Never scale web above 1 and never
# add workers. main.py binds 0.0.0.0:$PORT, which Dokku sets.
web: python main.py
