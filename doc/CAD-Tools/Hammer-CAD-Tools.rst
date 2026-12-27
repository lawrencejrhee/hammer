.. _cad-tools:

Hammer CAD Tools
===============================

Hammer has its CAD tool plugins in the ``hammer/<action>`` folders, also those for the tools of Cadence and Synopsys. Only the plugins for Siemens Calibre are in a repo of their own, ``hammer-mentor-plugins``. It is private since it contains tool-specific commands not yet cleared for public release. Access may be granted for Hammer users who already have licenses for Calibre. See the note about :ref:`plugins access <plugins-access>` for instructions for how to request access.

The structure of each repository is as follows:

* hammer

    * ACTION

        * TOOL_NAME

            * ``__init__.py`` contains the methods needed to implement the tool
            * ``defaults.yml`` contains the default :ref:`config` needed by the tool
        
        
ACTION is the Hammer action name (e.g. ``par``, ``synthesis``, ``drc``, etc.).
TOOL_NAME is the name of the tool, which is referenced in your configuration.
For example, if ACTION is ``par`` and TOOL_NAME is ``par_tool_foo``, the configuration would reference it as ``hammer.par.par_tool_foo``.
