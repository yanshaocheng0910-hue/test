import json
from pathlib import Path
import tempfile
import unittest
from .testnet_evidence import read_evidence


class EvidenceTests(unittest.TestCase):
    def test_absent_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(read_evidence(Path(tmp)/'missing.json')['passed'])

    def test_projection_drops_unapproved_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'receipt.json'
            p.write_text(json.dumps({'schema':1,'scope':'bounded_native_spot_testnet_acceptance','real_funds':False,
                'status':'failed','passed':False,'api_key':'must-not-return','account_id':'must-not-return',
                'orders':[{'label':'market_buy','signature':'must-not-return','account_id':'must-not-return'}],
                'checks':{'unexpected_account_identifier':True}, 'testnet_book_observation':{'bid':'1','api_key':'secret'}}))
            raw=json.dumps(read_evidence(p))
            self.assertNotIn('must-not-return',raw)
            self.assertNotIn('api_key',raw)
            self.assertNotIn('unexpected_account_identifier',raw)

    def test_other_scope_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'receipt.json';p.write_text('{"schema":1,"scope":"live","real_funds":true}')
            with self.assertRaises(ValueError): read_evidence(p)

if __name__=='__main__':unittest.main()
