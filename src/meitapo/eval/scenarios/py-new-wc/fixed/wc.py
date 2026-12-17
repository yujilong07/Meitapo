import sys

text = open(sys.argv[1], encoding="utf-8").read()
print(len(text.splitlines()), len(text.split()), len(text))
