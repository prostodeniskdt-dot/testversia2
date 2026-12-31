FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN --mount=type=secret,id=ca,target=/run/secrets/ca if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi && pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY --chmod=0444 bot.py library.py books.json quizzes.json ./
COPY --chmod=0444 images/*.jpg ./images/
RUN chmod 0555 /app/images
USER 10001:10001
CMD ["python", "bot.py"]
