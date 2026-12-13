"""The error stub functions raise until their plan phase is built."""


class NotImplementedPhase(NotImplementedError):
    """Raised by a stub; main() prints it as one line and exits with 2."""


def not_implemented(what, phase):
    raise NotImplementedPhase("%s: not implemented yet (plan phase %s)" % (what, phase))
