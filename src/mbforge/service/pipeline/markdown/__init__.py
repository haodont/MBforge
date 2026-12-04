"""Pipeline markdown stage — rough markdown assembly and E-SMILES insertion.

Detection-side modules live in :mod:`mbforge.service.pipeline.detection`; this
package only holds the markdown-resident modules:

- ``markers`` — shared regex markers for markdown processing.
- ``esmiles_insert`` — write ``esmiles`` blocks back into the rough markdown.
"""
