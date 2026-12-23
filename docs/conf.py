"""Sphinx configuration of the urbandata-fr documentation"""

from importlib.metadata import version as _version

project = "urbandata-fr"
author = "chourmo"
copyright = "chourmo"
release = _version("urbandata-fr")
version = ".".join(release.split(".")[:2])

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "myst_parser",
]

source_suffix = {".rst": "restructuredtext", ".md": "markdown"}
exclude_patterns = ["_build"]

# docstrings in the NumPy style (Parameters, Returns, Raises)
napoleon_google_docstring = False
napoleon_numpy_docstring = True
autodoc_typehints = "signature"
autodoc_member_order = "bysource"
# `name` in a docstring is a reference to a Python object, shown as code
default_role = "py:obj"

# the README is included in the home page
myst_heading_anchors = 3
suppress_warnings = ["myst.xref_missing"]

html_theme = "pydata_sphinx_theme"
html_title = f"urbandata-fr {release}"
html_theme_options = {
    "github_url": "https://github.com/chourmo/urbandata-fr",
    "navigation_with_keys": False,
}
