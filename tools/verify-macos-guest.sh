#!/bin/bash
# Run inside the dedicated Ubuntu guest. The toolchain and run evidence live
# on its persistent disk. This entry point does not communicate with a PLC.
set -euo pipefail

run=$1
cache="$HOME/.plcidf/macos"
export PYTHONPATH="$run/sdk/src"
export PYTHONDONTWRITEBYTECODE=1

commit=$(python3 -c 'from plc_idf.backends.open_linux import MATIEC_COMMIT; print(MATIEC_COMMIT)')
toolchain="$cache/matiec-$commit"
exec 9>"$cache/toolchain.lock"
flock 9

# Reuse only a toolchain that passes the SDK's normal integrity validation.
if ! python3 -m plc_idf.cli toolchain --toolchain-dir "$toolchain" --json >/dev/null; then
    printf 'Installing MatIEC %s in the PLC-IDF virtual machine\n' "$commit" >&2
    dependencies=(gcc g++ make autoconf automake bison flex libc6-dev)
    if ! dpkg-query -W -f='${db:Status-Status}\n' "${dependencies[@]}" 2>/dev/null |
        awk -v count="${#dependencies[@]}" '$0 == "installed" { found++ } END { exit found != count }'; then
        # The Ubuntu image can ship HTTP sources. HTTPS also works from guests
        # on networks that allow only TLS to the package mirror.
        sudo sed -i 's|^URIs: http://|URIs: https://|' /etc/apt/sources.list.d/ubuntu.sources
        sudo apt-get -o Acquire::Languages=none update >&2
        sudo apt-get install -y --no-install-recommends "${dependencies[@]}" >&2
    fi
    install_stage=$(mktemp -d "$cache/install.XXXXXXXX")
    trap 'rm -rf -- "$install_stage"' EXIT
    python3 "$run/bootstrap_open_linux.py" --directory "$install_stage/toolchain" --jobs 4 >&2 ||
        { [[ ! -f "$install_stage/toolchain/toolchain-build.log" ]] ||
            tail -n 30 "$install_stage/toolchain/toolchain-build.log" >&2; exit 1; }
    python3 -m plc_idf.cli toolchain --toolchain-dir "$install_stage/toolchain" --json >&2
    if [[ -e "$toolchain" ]]; then
        mv -- "$toolchain" "$install_stage/previous"
    fi
    mv -- "$install_stage/toolchain" "$toolchain"
fi
flock -u 9

python3 -m plc_idf.cli -C "$run/project" verify --toolchain-dir "$toolchain" --json
