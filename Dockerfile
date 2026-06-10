FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/  ./backend/
COPY frontend/ ./frontend/
RUN mkdir -p /app/data
EXPOSE 5000
ENV FLASK_ENV=production PORT=5000
CMD ["gunicorn","--chdir","backend","app:app","--bind","0.0.0.0:5000","--workers","2","--timeout","120","--access-logfile","-"]
