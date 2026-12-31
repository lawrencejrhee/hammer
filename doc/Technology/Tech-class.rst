Hammer Technologies
===================

Hammer currently has open-source technology plugins in the ``hammer/technology`` folder. Other proprietary technology plugins cannot be made public without 3-way NDAs or special agreements with their respective foundries.

The structure of each technology plugin package is as follows:

* hammer

    * TECHNOLOGY_NAME

        * ``__init__.py`` contains the tech class object and methods for PDK installation/extraction and getting :ref:`hooks<hooks>`.
        * ``<name>.tech.json`` contains the static information about the technology. See the section :ref:`tech-json` for a guide.
        * ``defaults.yml`` contains the default tech-specific :ref:`config`. See the section :ref:`tech-defaults` for a guide.

        * ACTION_NAME

            * ``__init__.py`` (optional) can contain a technology's implementation of an action. Commonly, this is used for the SRAM compilation action.

            * TOOL_NAME

                * ``__init__.py`` (optional) contains callable :ref:`hook<hooks>` methods specific to the technology and tool, if there are too many to put in TECHNOLOGY_NAME/__init__.py. 

Resources that are needed may go in this directory structure where necessary.

HammerTechnology Class
----------------------

The HammerTechnology class is the base class that all technology plugins should inherit from and is defined in ``hammer/tech/__init__.py``. Particularly useful methods are:

* ``gen_config``: the plugin subclass should override this method to generate the tech config. See the next section (:ref:`tech-json`) for details.
* ``post_install_script``: the plugin subclass should override this method to apply any non-default PDK installation steps or hotfixes in order to set up the technology libraries for use with Hammer.
* ``read_libs``: this is a particularly powerful method to read the libraries contained in the ``tech.json`` file and filter them using the filters also contained the same file. See the :ref:`filters` section for details.
* ``get_tech_<action>_hooks``: these methods are necessary if tech--specific hooks are needed, and must return a list of hooks when a given tool name implementing the relevant action is called. Refer to the :ref:`hooks` section for details about how to write hooks. 

A plugin can also extend the class of another technology plugin, such as ``SKY130Tech``. A plugin that extends ``SKY130Tech`` and has a ``<name>.tech.json`` keeps this file as its tech config, unless its own class has a ``gen_config``. It gets the ``technology.sky130`` settings that its ``defaults.yml`` leaves out from the sky130 plugin.

A plugin that writes changed copies of its libraries or decks into ``self.cache_dir`` must name them as ``cache/<path>`` in its tech config, or put them directly into this folder and set the class attribute ``override_with_cached_files = True``. With the attribute, the tools read each copy instead of the file of the same name. The sky130 plugin sets it, so a plugin that started as a copy of it needs the line too. A plugin that extends ``SKY130Tech`` and has a ``<name>.tech.json`` gets only the cached files that this file names, unless it sets the attribute itself.
