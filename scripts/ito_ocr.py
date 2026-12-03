"""Reusable, thread-local Tesseract engines with a command-line fallback."""

import ctypes
from ctypes.util import find_library
from functools import lru_cache
import os
from pathlib import Path
import shutil
from threading import local
import weakref

import numpy as np
import pytesseract


_STATE = local()


class _Library:
    def __init__(self):
        self.directory = None
        executable = shutil.which(pytesseract.pytesseract.tesseract_cmd)
        folder = Path(executable).parent if executable else None
        if os.name == "nt":
            if folder is None:
                raise OSError("Tesseract executable not found")
            self.directory = os.add_dll_directory(str(folder))
            library = str(folder / "libtesseract-5.dll")
        else:
            library = find_library("tesseract")
            if library is None:
                raise OSError("Tesseract library not found")
        try:
            self.api = ctypes.CDLL(library)
            pointer, integer = ctypes.c_void_p, ctypes.c_int
            signatures = {
                "TessBaseAPICreate": ([], pointer),
                "TessBaseAPIInit3": ([pointer, ctypes.c_char_p, ctypes.c_char_p], integer),
                "TessBaseAPISetVariable": ([pointer, ctypes.c_char_p, ctypes.c_char_p], integer),
                "TessBaseAPISetPageSegMode": ([pointer, integer], None),
                "TessBaseAPISetImage": ([pointer, pointer, integer, integer, integer, integer], None),
                "TessBaseAPIRecognize": ([pointer, pointer], integer),
                "TessBaseAPIGetIterator": ([pointer], pointer),
                "TessResultIteratorGetUTF8Text": ([pointer, integer], pointer),
                "TessResultIteratorConfidence": ([pointer, integer], ctypes.c_float),
                "TessResultIteratorNext": ([pointer, integer], integer),
                "TessResultIteratorDelete": ([pointer], None),
                "TessDeleteText": ([pointer], None),
                "TessBaseAPIClear": ([pointer], None),
                "TessBaseAPIClearAdaptiveClassifier": ([pointer], None),
                "TessBaseAPIDelete": ([pointer], None),
                "TessMonitorCreate": ([], pointer),
                "TessMonitorSetDeadlineMSecs": ([pointer, integer], None),
                "TessMonitorDelete": ([pointer], None),
            }
            for name, (arguments, result) in signatures.items():
                function = getattr(self.api, name)
                function.argtypes, function.restype = arguments, result
        except (OSError, AttributeError):
            if self.directory is not None:
                self.directory.close()
            raise
        self.datapath = os.environ.get("TESSDATA_PREFIX")
        if self.datapath is None and folder is not None and (folder / "tessdata").is_dir():
            self.datapath = str(folder / "tessdata")


@lru_cache(maxsize=1)
def _native_library():
    try:
        return _Library()
    except (OSError, AttributeError):
        return None


def _release(api, engine, monitor):
    if monitor:
        api.TessMonitorDelete(monitor)
    if engine:
        api.TessBaseAPIDelete(engine)


class _Engine:
    def __init__(self, library, whitelist="0123456789"):
        self.api = api = library.api
        self.engine = engine = api.TessBaseAPICreate()
        monitor = None
        try:
            if not engine:
                raise RuntimeError("Could not create Tesseract engine")
            path = os.fsencode(library.datapath) if library.datapath else None
            if api.TessBaseAPIInit3(engine, path, b"eng"):
                raise RuntimeError("Could not initialize Tesseract engine")
            if not api.TessBaseAPISetVariable(
                engine, b"tessedit_char_whitelist", whitelist.encode("ascii")
            ):
                raise RuntimeError("Could not configure Tesseract alphabet")
            monitor = api.TessMonitorCreate()
            if not monitor:
                raise RuntimeError("Could not create Tesseract deadline monitor")
        except BaseException:
            _release(api, engine, monitor)
            raise
        self.monitor = monitor
        self._finalizer = weakref.finalize(self, _release, api, engine, monitor)

    def read(self, image, segmentation, timeout):
        api, engine = self.api, self.engine
        data = np.ascontiguousarray(image, dtype=np.uint8)
        height, width = data.shape
        if data.size and np.ptp(data) == 0:
            return "", 0
        # Match a fresh CLI invocation: no adaptive state may cross images.
        api.TessBaseAPIClearAdaptiveClassifier(engine)
        api.TessBaseAPISetPageSegMode(engine, segmentation)
        api.TessBaseAPISetImage(engine, data.ctypes.data, width, height, 1, data.strides[0])
        api.TessMonitorSetDeadlineMSecs(self.monitor, max(1, int(timeout * 1000)))
        iterator = None
        words = []
        try:
            if api.TessBaseAPIRecognize(engine, self.monitor):
                raise RuntimeError("Tesseract recognition failed or timed out")
            iterator = api.TessBaseAPIGetIterator(engine)
            if iterator:
                while True:
                    # RIL_WORD is 3 in Tesseract's C API.
                    pointer = api.TessResultIteratorGetUTF8Text(iterator, 3)
                    if pointer:
                        try:
                            text = ctypes.string_at(pointer).decode("utf-8").strip()
                        finally:
                            api.TessDeleteText(pointer)
                        if text:
                            # pytesseract's DICT output truncates TSV confidence
                            # to integers. Preserve that existing selection behavior.
                            confidence = float(int(api.TessResultIteratorConfidence(iterator, 3)))
                            words.append((text, confidence))
                    if not api.TessResultIteratorNext(iterator, 3):
                        break
            return "".join(text for text, _ in words), min(
                (confidence for _, confidence in words), default=0)
        finally:
            if iterator:
                api.TessResultIteratorDelete(iterator)
            api.TessBaseAPIClear(engine)


def _native_engine(whitelist="0123456789"):
    if not hasattr(_STATE, "engines"):
        _STATE.engines = {}
    if whitelist not in _STATE.engines:
        library = _native_library()
        try:
            _STATE.engines[whitelist] = _Engine(library, whitelist) if library else None
        except RuntimeError:
            # A CLI-only installation remains supported, including builds
            # without a matching shared library or C API deadline functions.
            _STATE.engines[whitelist] = None
    return _STATE.engines[whitelist]


def read_digits(image, segmentation, *, timeout):
    return read_text(image, segmentation, timeout=timeout, whitelist="0123456789")


def read_text(image, segmentation, *, timeout, whitelist):
    engine = _native_engine(whitelist)
    if engine is not None:
        return engine.read(image, segmentation, timeout)
    result = pytesseract.image_to_data(
        image, config=f"--psm {segmentation} -c tessedit_char_whitelist={whitelist}",
        output_type=pytesseract.Output.DICT, timeout=timeout)
    words = [(text.strip(), float(confidence))
             for text, confidence in zip(result["text"], result["conf"]) if text.strip()]
    return "".join(text for text, _ in words), min(
        (confidence for _, confidence in words), default=0)
