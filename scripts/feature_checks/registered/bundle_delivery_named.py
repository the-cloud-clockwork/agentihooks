from functools import partial

from scripts.feature_checks import development_sections_named

check = partial(development_sections_named.named, manifesto="DELIVERY-REQUIREMENTS-MANIFESTO", document="delivery.")
