FROM python:3.12-slim
COPY guard.py /guard.py
RUN python /guard.py --selftest
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65534
EXPOSE 2375
CMD ["python", "/guard.py"]
