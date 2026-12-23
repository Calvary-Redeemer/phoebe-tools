# The website job's container: a browser, the ChurchCo login, and the Drive key, apart from Hermes.
# The tag must match the playwright version in requirements.txt. The code is mounted, not copied in.
FROM mcr.microsoft.com/playwright/python:v1.66.1-noble
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /opt/tools
USER 1002:100
CMD ["python", "-u", "-m", "servers.churchco.worker"]
