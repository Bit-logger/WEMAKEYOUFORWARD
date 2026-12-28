"""Web server settings. gunicorn reads this file by itself when it is started from this folder, so the Azure App
Service startup command is simply:  gunicorn app:app
(procfile and render.yaml pass the same values on the command line, which take priority there.)"""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
worker_class = "gthread"
# Worker processes per server. App Service Basic/Standard B1/S1 has 1 CPU: set WEB_CONCURRENCY=2 there.
workers = int(os.environ.get("WEB_CONCURRENCY") or 4)
# A thread mostly waits for the database. Measured with 2 processes and 500 users: 95% of the pages within 1.8 s with 8
# threads, 0.4 s with 24, for about 90 MB more memory.
threads = 24
timeout = 60                    # the AI calls answer within 35 seconds or give up
graceful_timeout = 30
# Azure's front end keeps connections open and uses them again (idle limit about 4 minutes). If this server closes one
# first, the next request on it fails with a 502. So keep them open longer than Azure does.
keepalive = 250
max_requests = 20000            # recycle workers now and then (guards against slow memory leaks)
max_requests_jitter = 4000      # never both workers at the same moment
worker_tmp_dir = "/dev/shm" if os.path.isdir("/dev/shm") else None  # nosec B108 - avoids stalls on slow disks
errorlog = "-"
accesslog = None                # addresses can contain private codes; Application Insights records requests without them


def post_worker_init(worker):
    """Each server process looks for due job alerts and ending jobs; the database makes sure each is sent once."""
    import job_alerts
    job_alerts.keep_checking(worker.wsgi)
