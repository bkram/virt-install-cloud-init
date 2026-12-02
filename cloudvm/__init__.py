"""Deploy cloud images to a libvirt hypervisor and configure them with cloud-init."""

__version__ = "2.0.0"


class CloudVMError(Exception):
    """Report a failure the user can act on.

    The command-line entry points print the message without a traceback and
    exit 1, so the message must say what went wrong and, where possible, what
    to do about it.
    """
