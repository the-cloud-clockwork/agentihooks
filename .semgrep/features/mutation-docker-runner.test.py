# ruleid: feature-mutation-docker-runner
def planned(args, root):
    files = sorted({test_file(test) for test in tests})
    browser = str(needs_browser(root, files)).lower()
    with Path(output).open("a") as stream:
        stream.write(f"browser={browser}\n")


# ok: feature-mutation-docker-runner
def planned(args, root):
    files = sorted({test_file(test) for test in tests})
    browser = str(needs_browser(root, files)).lower()
    docker = str(needs_docker(root, files)).lower()
    with Path(output).open("a") as stream:
        stream.write(f"browser={browser}\n")
        stream.write(f"docker={docker}\n")
