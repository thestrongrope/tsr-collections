"""What the server runs: the API and the reader's web pages in one app."""

import reader
from api import app

reader.add_to(app)
