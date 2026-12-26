"""What the server runs: the API and the reader's web pages in one app."""

import quran_hadith
import reader
from api import app

app.include_router(quran_hadith.router)
reader.add_to(app)
