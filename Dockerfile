FROM --platform=linux/amd64 python:3.12-slim-bookworm
RUN pip install --no-cache-dir harbor==0.27.0
WORKDIR /harness
# Copy only the harness package: the repo root holds .env.team with API keys
COPY vjpel /harness/vjpel
