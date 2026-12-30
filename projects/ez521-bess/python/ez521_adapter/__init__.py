"""Private Easy521 compatibility adapter; not part of the public PLC-IDF SDK.

Preserves the previously verified vendor host/build interfaces. Native target
execution evidence does not generalize to other devices. Generic compiler and
lease services are imported from the installed/public plc_idf SDK.
"""
from plc_idf import __version__
