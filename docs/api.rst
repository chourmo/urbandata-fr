API reference
=============

.. currentmodule:: urbandata_fr

Providers
---------

Each provider has the same interface: ``search(...)`` returns a DataFrame with
one row per downloadable file, and ``download(folder, ...)`` downloads the
rows of a search.

.. autoclass:: DataGouv
   :members:
   :inherited-members:

.. autoclass:: Geoplateforme
   :members:
   :inherited-members:

.. autoclass:: LidarHD
   :members:
   :inherited-members:

.. autoclass:: BDOrtho
   :members:
   :inherited-members:

.. autoclass:: TransportDataGouv
   :members:
   :inherited-members:

.. autoclass:: OpenStreetMap
   :members:
   :inherited-members:

.. autoclass:: DiDo
   :members:
   :inherited-members:

.. autoclass:: Provider
   :members:

Synchronisation with a catalog
------------------------------

.. autofunction:: sync

.. autofunction:: pending

.. autofunction:: validate_download

.. autofunction:: urbandata_fr.sync.clean

``urbandata_fr.sync.PROVIDERS`` maps the names usable as ``provider`` in a
download configuration to their class: ``datagouv`` (`DataGouv`),
``geoplateforme`` (`Geoplateforme`), ``openstreetmap`` (`OpenStreetMap`) and
``dido`` (`DiDo`).
``urbandata_fr.sync.TILE_PROVIDERS`` adds the caches of tiles, ``lidarhd``
(`LidarHD`) and ``bdortho`` (`BDOrtho`), which ``sync`` leaves as they are.

Conversion to Parquet
---------------------

.. autofunction:: convert

.. autofunction:: infer_types

OpenStreetMap files
-------------------

.. autofunction:: read_osm

.. autofunction:: convert_osm

Command line
------------

The ``urbandata-fr`` command searches and downloads the resources of
transport.data.gouv.fr; ``urbandata-fr --help`` lists its options (see the
home page).
