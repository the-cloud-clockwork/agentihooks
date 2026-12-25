### Fixed

- The fresh session check `step-starvation-rounds` asks again, up to four times, for a store read that gets no answer in time. A session start gives up on each read after one second, so one late read recorded a healthy fix as failed.
