"""Private desktop bridge lock retained for this target's legacy tooling.

The shared SDK supplies resource leases. This application owns the vendor
desktop resource name; acquiring a lease does not perform a device operation.
"""
from plc_idf.lease import LeaseSet, device_resource


def bridge_lease(busid: str, vidpid: str, **kwargs) -> LeaseSet:
    """Reserve one USB port and the legacy vendor desktop as an atomic lease set.

    busid/vidpid use USB enumeration syntax. Extra arguments are forwarded to
    SDK LeaseSet. The caller must enter the returned context; contention raises
    a lease exception without probing or writing the PLC.
    """
    return LeaseSet([device_resource(busid, vidpid), "autoshop:interactive-desktop"], **kwargs)
