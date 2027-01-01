class ClassifierError(Exception):
    pass


class ClassifierInputError(ClassifierError):
    pass


class ClassifierRequestError(ClassifierError):
    pass


class ClassifierUnavailable(ClassifierError):
    pass


class BackendFailure(ClassifierError):
    pass
