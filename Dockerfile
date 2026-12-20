FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py ./bot.py
COPY index.html ./index.html

ENV PORT=8080
ENV INDEX_HTML=/app/index.html
ENV DB_PATH=/data/mrkt.db
EXPOSE 8080

CMD ["python", "bot.py"]
