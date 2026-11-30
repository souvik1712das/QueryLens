"""QueryLens v4 entry point.

Run with:
    streamlit run app_v4.py

v3 remains available at app_v3.py as the stable reference build.
"""

from querylens.logging_config import configure_logging
from querylens.ui.app import main

if __name__ == "__main__":
    configure_logging()
    main()
