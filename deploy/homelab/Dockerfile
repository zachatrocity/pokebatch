FROM python:3.13-slim
RUN useradd --create-home --uid 1000 scanner
WORKDIR /srv/pokebatch
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY static static
COPY ingress.py .
RUN chmod -R a+rX app static ingress.py
USER scanner
CMD ["uvicorn","ingress:serve","--host","0.0.0.0","--port","8795","--no-proxy-headers"]
