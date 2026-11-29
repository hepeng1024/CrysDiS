FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PORT=8080
ENV HOST=0.0.0.0

WORKDIR /app

ARG CRYSDIS_ABTEM=0

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY README.md ./
COPY CrysDiS.py CrysDiS_animation.py CrysDiS_markers.py CrysDiS_views.py CrysDiS_abtem.py CrysDiS_abtem_backend.py ./
COPY custom_crystals_local.json ./

RUN pip install --no-cache-dir --upgrade pip \
    && if [ "$CRYSDIS_ABTEM" = "1" ]; then pip install --no-cache-dir '.[abtem]'; else pip install --no-cache-dir .; fi

RUN mkdir -p data outputs

EXPOSE 8080

CMD ["python", "CrysDiS.py"]
