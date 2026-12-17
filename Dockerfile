# Underwriting agents: one image, two commands. ECS runs "specialty-ai web" and "specialty-ai worker".
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir --prefix=/install ".[web,aws]"

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SAI_DATA_DIR=/app/data SAI_VAR_DIR=/tmp/sai
COPY --from=build /install /usr/local
COPY data /app/data
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001
EXPOSE 8000
CMD ["specialty-ai", "web", "--host", "0.0.0.0", "--port", "8000"]
