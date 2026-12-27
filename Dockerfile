FROM python:3.12-slim

LABEL org.opencontainers.image.title="ATS/DELTA MCP Server" \
      org.opencontainers.image.description="Zero-dependency stdio MCP server querying local SQLite tech hiring, salary, and stack-delta intelligence across Greenhouse, Lever, Ashby, and SmartRecruiters." \
      org.opencontainers.image.source="https://github.com/HSG020/ats-delta" \
      org.opencontainers.image.url="https://ats-delta-terminal.kanyewestbow.workers.dev" \
      org.opencontainers.image.licenses="MIT" \
      io.modelcontextprotocol.server.name="io.github.HSG020/ats-delta"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ATS_DELTA_DB=/data/ats_delta.sqlite3

WORKDIR /app

COPY ats_delta_mcp_server.py ats_delta_engine.py discover_slugs.py README.md LICENSE ./

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin mcp \
    && mkdir -p /data \
    && chown -R mcp:mcp /app /data

USER mcp
VOLUME ["/data"]

ENTRYPOINT ["python3", "/app/ats_delta_mcp_server.py"]
