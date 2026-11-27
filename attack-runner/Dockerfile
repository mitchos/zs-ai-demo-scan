FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir openai rich "mcp[cli]>=1.9,<2"
COPY runner.py das_probe.py ./
ENTRYPOINT ["python", "runner.py"]
