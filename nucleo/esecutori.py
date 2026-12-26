"""Gruppi di thread riservati: uno strumento lento non deve fermare la musica che sta suonando.

asyncio.to_thread usa un solo gruppo di thread per tutto il server: se download, ricerche e OCR lo occupano per intero,
chi viene dopo aspetta. La musica legge e scrive i brani mentre l'Echo li suona, quindi ha thread propri.
"""

import asyncio
import contextvars
import functools
from concurrent.futures import ThreadPoolExecutor

# lettura e scrittura dei brani serviti al bridge: operazioni brevissime
DISCO_MUSICA = ThreadPoolExecutor(max_workers=2, thread_name_prefix="disco-musica")
# ricerche e indirizzi audio di YouTube: qualche secondo l'una
YOUTUBE = ThreadPoolExecutor(max_workers=4, thread_name_prefix="youtube")
THREAD_STRUMENTI = 32  # il default di Python è CPU + 4: pochi, perché quasi tutti aspettano la rete


async def in_thread(gruppo: ThreadPoolExecutor, fn, *args, **kwargs):
    """Come asyncio.to_thread, ma nel gruppo di thread indicato."""
    contesto = contextvars.copy_context()
    chiamata = functools.partial(contesto.run, fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(gruppo, chiamata)


def prepara() -> None:
    """Gruppo di thread comune degli altri strumenti (chiamata all'avvio del server)."""
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=THREAD_STRUMENTI, thread_name_prefix="strumenti")
    )
