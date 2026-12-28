### Added

- A Helm chart, `ci-box-settings`, that keeps the throwaway files of CI jobs in memory on the machines it names and lets a machine drop its CI state by itself after a power cut. On six busy machines, together with Docker layers kept in memory, drive writes fell from 45 TB a day to a rate of 8 TB, measured over an hour.
- Three options of that chart for a single machine: free memory it holds, a pod folder on a disk of its own, and a root disk saved every few seconds.
- A Helm chart, `ci-runners`, for one set of throwaway GitHub Actions runners on Kubernetes: on GitHub's own chart it adds a network rule, a refusal of jobs whose code is not in the repository and a quota.
- An image, `agentihooks-ci-docker`, that runs Docker beside a CI runner and keeps its layers in memory: its data lies on a disk of its own that is dropped with the pod, and removing a container saves nothing.
- A guide for running a CI platform on your own Kubernetes machines, and reference pages for the settings of a CI machine and for the runner sets.
- The charts of the CI platform are published with every release, and as a dev version when a push to `dev` changes one.
