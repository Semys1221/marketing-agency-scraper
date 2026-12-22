FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py niches.py cities.json zone_idf.json zone_30km.json jobs.json done_queries.txt.gz ./
CMD ["python", "-u", "main.py"]
