"""Stream signed UTF-8 SQLite collection documents one monthly voucher at a time."""
import codecs
import hashlib
import json
from tally_errors import ConnectorError


class Document:
    def __init__(self, blob):
        self.blob = blob
        self.decoder = codecs.getincrementaldecoder('utf8')()
        self.parser = json.JSONDecoder()
        self.buffer = ''
        self.pos = 0
        self.sha = hashlib.sha256()

    def more(self):
        block = self.blob.read(65536)
        if not block:
            return False
        self.sha.update(block)
        self.buffer = self.buffer[self.pos:] + self.decoder.decode(block)
        self.pos = 0
        return True

    def peek(self):
        while True:
            if self.pos == len(self.buffer) and not self.more():
                raise ConnectorError('Unexpected end of collection source.')
            char = self.buffer[self.pos]
            if char not in ' \t\r\n':
                return char
            self.pos += 1

    def take(self, expected):
        if self.peek() != expected:
            raise ConnectorError('Invalid collection source structure.')
        self.pos += 1

    def value(self):
        self.peek()
        while True:
            try:
                value, end = self.parser.raw_decode(self.buffer,self.pos)
            except json.JSONDecodeError:
                if self.more():
                    continue
                raise
            if end == len(self.buffer) and self.more():
                continue
            self.pos = end
            return value

    def skip(self):
        opening = self.peek()
        if opening not in '[{':
            self.value()
            return
        self.pos += 1
        closing = ']' if opening == '[' else '}'
        if self.peek() != closing:
            while True:
                if opening == '{':
                    self.value()
                    self.take(':')
                self.skip()
                if self.peek() == closing:
                    break
                self.take(',')
        self.take(closing)

    def members(self):
        self.take('{')
        if self.peek() != '}':
            while True:
                key = self.value()
                self.take(':')
                yield key
                if self.peek() == '}':
                    break
                self.take(',')
        self.take('}')

    def monthly_entries(self):
        for target in ('source_evidence','monthly'):
            for key in self.members():
                if key == target:
                    break
                self.skip()
            else:
                raise ConnectorError('Missing monthly receipt evidence.')
        for key in self.members():
            yield key,self.value()
    def monthly(self, expected):
        yield from self.monthly_entries()
        while block := self.blob.read(65536):
            self.sha.update(block)
        if self.sha.hexdigest() != expected:
            raise ConnectorError('Collection audit source failed publication digest verification.')
