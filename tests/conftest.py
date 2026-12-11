import os
import tempfile

# Tests run offline: rule-based extraction, CSV connector, throwaway data directory.
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="invoice-tests-")
os.environ["GEMINI_API_KEY"] = ""
os.environ["CONNECTOR"] = "csv"
os.environ["AUTO_POST"] = "true"
