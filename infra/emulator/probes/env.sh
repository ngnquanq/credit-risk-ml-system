# Source on the lab host. Credentials stay in the emulator's own file; nothing is printed.
export EMU_HOME="${EMU_HOME:-$HOME/crs-logs/p0/emulator-home}"
export EMU_IP="${EMU_IP:-192.168.49.50}"
export AWS_ENDPOINT_URL="https://$EMU_IP:9297"
export AWS_CA_BUNDLE="$EMU_HOME/9297/ca.pem"
export AWS_SHARED_CREDENTIALS_FILE="$EMU_HOME/9297/emulator_credentials"
export AWS_DEFAULT_REGION=us-east-1
export PATH="$HOME/crs-logs/p0/venv/bin:$HOME/crs-lab-bin:$PATH"
