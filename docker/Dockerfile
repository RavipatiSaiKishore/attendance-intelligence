FROM python:3.12-slim-bookworm AS api

WORKDIR /srv

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY app ./app

RUN pip install --no-cache-dir .

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM api AS ui
RUN pip install --no-cache-dir '.[ui]'
COPY scripts/attendance_ui.py ./scripts/attendance_ui.py
EXPOSE 8501
CMD ["streamlit", "run", "scripts/attendance_ui.py", "--server.address", "0.0.0.0", "--server.headless", "true"]
