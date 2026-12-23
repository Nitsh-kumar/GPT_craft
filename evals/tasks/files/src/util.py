def slugify(text):
    return text.lower().replace(" ", "-")


def retry_limit():
    return 5
