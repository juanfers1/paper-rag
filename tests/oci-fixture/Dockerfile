FROM python:3.12-alpine3.22@sha256:a190708a2dec1bd18b1decb539f8e8f5407abaa9bf39cacda583f7f8c11db322

RUN mkdir -p /opt/paper-rag/bin /input /output /work /home/sandbox \
    && chmod 0555 /opt/paper-rag /opt/paper-rag/bin /input /output \
    && chmod 0777 /work /home/sandbox
COPY --chmod=0555 compile_fixture.py /opt/paper-rag/bin/compile
COPY --chmod=0555 audit_fixture.py /opt/paper-rag/bin/audit

USER 65532:65532
