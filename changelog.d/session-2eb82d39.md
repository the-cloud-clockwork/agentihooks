### Added

- A Helm chart, `ci-box-settings`, that keeps the throwaway files of CI jobs in memory on the machines it names and lets a machine drop its CI state by itself after a power cut. It ran on one machine so far, and its saving in drive writes is not measured yet.
- A guide for running a CI platform on your own Kubernetes machines, and a reference page for the settings of a CI machine.
- The charts of the CI platform are published with every release, and as a dev version when a push to `dev` changes one.
