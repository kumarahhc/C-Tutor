# Sandbox image: compiles and runs untrusted student C code.
# Build once:   docker build -t ceval-sandbox ./docker
FROM gcc:14

RUN apt-get update \
 && apt-get install -y --no-install-recommends valgrind cppcheck python3 \
 && rm -rf /var/lib/apt/lists/*

# Unprivileged user; student programs run as this user.
RUN useradd --create-home --shell /usr/sbin/nologin runner

COPY sandbox_runner.py /opt/ceval/sandbox_runner.py
RUN chmod 555 /opt/ceval/sandbox_runner.py

USER runner
WORKDIR /tmp
ENTRYPOINT ["python3", "/opt/ceval/sandbox_runner.py"]
