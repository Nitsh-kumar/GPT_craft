from util import retry_limit, slugify

DEBUG = False
TITLE = "Harbor"


def main():
    print(slugify(TITLE), retry_limit())
