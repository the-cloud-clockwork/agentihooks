### Changed

- The swarm smoke, chart in kind and swarm worker image jobs build their images
  without a layer cache of their own, because restoring one took longer than
  building. The worker image still reads the layers of its published dev image.
