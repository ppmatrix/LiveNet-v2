FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt requirements-web.txt ./

RUN pip install --no-cache-dir -r requirements-web.txt

COPY app ./app
COPY wsgi.py .
COPY alembic.ini .
COPY migrations ./migrations

EXPOSE 8000

CMD ["flask", "--app", "wsgi:app", "run", "--host=0.0.0.0", "--port=8000"]
