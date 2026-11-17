FROM public.ecr.aws/docker/library/python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir pg8000==1.31.5 scramp==1.4.5 && \
    python -c "import urllib.request; urllib.request.urlretrieve('https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem', '/app/rds-global-bundle.pem')"
COPY app.py .
USER 1000
EXPOSE 8080
CMD ["python", "app.py"]
