FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PORT=8080
ENV HOST=0.0.0.0

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY README.md ./
COPY CrysDiS.py CrysDiS_animation.py CrysDiS_markers.py CrysDiS_views.py CrysDiS_scene.py CrysDiS_abtem.py CrysDiS_abtem_backend.py CrysDiS_batch.py CrysDiS_startup.py ./
COPY CrysDiS_stack.py CrysDiS_observation.py CrysDiS_multiphase_ui.py ./
COPY CrysDiS_numerics.py ./
COPY custom_crystals_local.json ./

# Fail during the build if the source list drifts from the package metadata.
RUN python -c "from pathlib import Path; import tomllib; modules = tomllib.loads(Path('pyproject.toml').read_text())['tool']['setuptools']['py-modules']; missing = [name for name in modules if not Path(name + '.py').is_file()]; assert not missing, 'Missing application modules: ' + ', '.join(missing)"

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

RUN mkdir -p data outputs

EXPOSE 8080

CMD ["python", "CrysDiS.py"]
