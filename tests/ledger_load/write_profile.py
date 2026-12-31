import cProfile
import io
import pstats

from scripts.swarm_ledger import api_service


original = api_service.WriteHandler.do_POST


def measured(handler: api_service.WriteHandler) -> None:
    with cProfile.Profile() as profile:
        original(handler)
    stream = io.StringIO()
    pstats.Stats(profile, stream=stream).sort_stats("cumulative").print_stats(35)
    print(stream.getvalue(), flush=True)


api_service.WriteHandler.do_POST = measured

if __name__ == "__main__":
    api_service.main()
