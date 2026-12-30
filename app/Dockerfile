FROM python:3.12-slim

WORKDIR /app
COPY server.py /app/server.py

ENV HOST=0.0.0.0
ENV PORT=8000
EXPOSE 8000

CMD ["python", "/app/server.py"]
