import unittest, urllib.error
from unittest.mock import patch
import core

class Tests(unittest.TestCase):
    def test_location(self):
        for job,company,expected in [
            ('Hawthorn VIC 3122','','Hawthorn'),('Glen Waverley, Melbourne VIC','','Glen Waverley'),
            ('3150','','Possible suburb'),('Sydney or Melbourne','','Keep'),('Geelong VIC','Melbourne','Skip'),
            ('Sydney NSW','Melbourne','Skip'),('Australia Remote','Sydney','Keep'),
            ('Remote NSW only','Melbourne','Skip'),('Australia','Victoria, Australia','Keep'),
            ('','Hawthorn VIC','Keep'),('','Sydney NSW','Skip'),('','','Skip')]:
            with self.subTest(job=job,company=company):
                self.assertIn(expected,' '.join(core.locate(job,company)))
    def test_foreign_locations(self):
        for job,company,expected in [
            ('Melbourne, Florida, United States','Hawthorn VIC','Skip'),
            ('Melbourne, FL, United States','Melbourne VIC','Skip'),
            ('Wellington, New Zealand','Hawthorn VIC','Skip'),
            ('Victoria, BC, Canada','Melbourne VIC','Skip'),
            ('Remote - Overseas','Hawthorn VIC','Skip'),
            ('Overseas remote','Melbourne VIC','Skip'),
            ('Remote - US','Melbourne VIC','Skip'),
            ('Montreal, Canada','Melbourne VIC','Skip'),
            ('','Melbourne, Florida, United States','Skip'),
            ('Melbourne VIC','','Keep'),
            ('Melbourne VIC or Sydney NSW','','Keep'),
            ('Melbourne VIC or Geelong VIC','','Keep'),
            ('Melbourne VIC / Wellington, New Zealand','','Keep'),
            ('Melbourne, Florida or Melbourne VIC','Melbourne VIC','Keep'),
            ('Remote - Australia','Sydney NSW','Keep'),
            ('Remote, Australia','','Keep')]:
            with self.subTest(job=job,company=company):
                self.assertIn(expected,' '.join(core.locate(job,company)))
    def test_vic_suburbs_not_foreign(self):
        for suburb in ['Richmond VIC','Brighton VIC','St Kilda VIC','Box Hill VIC',
                       'Werribee VIC','Craigieburn VIC','Sunbury VIC']:
            with self.subTest(suburb=suburb):
                result=' '.join(core.locate(suburb,'Sydney NSW'))
                self.assertIn('Keep',result)
                self.assertNotIn('Overseas',result)
    def test_torquay_regional_not_foreign(self):
        result=' '.join(core.locate('Torquay VIC','Sydney NSW'))
        self.assertIn('Skip',result)
        self.assertNotIn('Overseas',result)
    def test_remote_australia_variants(self):
        for job in ['Remote Australia (APAC)','Remote Australia and New Zealand',
                    'Global remote Australia']:
            with self.subTest(job=job):
                self.assertIn('Keep',' '.join(core.locate(job,'')))
    def test_foreign_melbourne_variants(self):
        for job in ['Melbourne U.S.A.','Melbourne (Florida)','Melbourne FL USA',
                    'Melbourne, UK']:
            with self.subTest(job=job):
                self.assertIn('Skip',' '.join(core.locate(job,'Hawthorn VIC')))
    def test_ambiguous_world_regions_not_foreign(self):
        for job in ['APAC','EMEA','LATAM','Worldwide']:
            with self.subTest(job=job):
                result=' '.join(core.locate(job,'Hawthorn VIC'))
                self.assertIn('Keep',result)
                self.assertNotIn('Overseas',result)
    def test_melbourne_keeps_suburb(self):
        for job,expected in [('Melbourne VIC, Richmond','Richmond'),
                             ('Melbourne VIC (Richmond)','Richmond'),
                             ('Melbourne VIC 3122','Hawthorn')]:
            with self.subTest(job=job):
                self.assertIn(expected,' '.join(core.locate(job,'')))
    def test_melbourne_prefix_suburb_detail(self):
        for job,suburb in [('South Melbourne VIC','South Melbourne'),
                           ('Port Melbourne VIC','Port Melbourne')]:
            with self.subTest(job=job):
                result=' '.join(core.locate(job,''))
                self.assertIn('Keep',result)
                self.assertIn(suburb,result)
    def test_foreign_company_rejected(self):
        for company in ['Melbourne, Florida, United States','Melbourne (Florida)',
                        'Melbourne, UK','Richmond, London, UK']:
            with self.subTest(company=company):
                self.assertIn('Skip',' '.join(core.locate('',company)))
    def test_new_south_wales_is_australian(self):
        for job in ['New South Wales','Remote - New South Wales','New South Wales, Australia']:
            with self.subTest(job=job):
                result=' '.join(core.locate(job,'Hawthorn VIC'))
                self.assertIn('Skip',result)
                self.assertNotIn('Overseas',result)
    def test_missing(self):
        with self.assertRaisesRegex(core.ApiError,'Enter a DeepSeek API key'): core.check('')
    @patch('core.api')
    def test_block(self,api):
        for response in [{'is_available':False},{},None]:
            api.reset_mock()
            api.return_value=response
            with self.assertRaises(core.ApiError): core.review('test')
            self.assertEqual(api.call_count,1)
    @patch('urllib.request.urlopen')
    def test_status(self,url):
        for code in (401,402,403,429,503):
            url.side_effect=urllib.error.HTTPError('url',code,'',{},None)
            with self.assertRaisesRegex(core.ApiError,str(code)): core.check('test')
        url.side_effect=TimeoutError()
        with self.assertRaisesRegex(core.ApiError,'network'): core.check('test')
    @patch('core.api',return_value={'is_available':True,'balance_infos':[{'total_balance':'12','currency':'CNY'}]})
    def test_valid(self,api):
        self.assertIn('12 CNY',core.check('test'))

    @patch('core.api')
    def test_review(self,api):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        for reason,body,error in [('stop','Full text',None),('length','Partial text','Partial review saved'),
                                  ('length','','Output limit reached'),('stop',' ','without text'),
                                  ('content_filter','','filtered'),('insufficient_system_resource','','ended unexpectedly')]:
            with self.subTest(reason=reason,body=body), TemporaryDirectory() as d, patch.object(core,'ROOT',Path(d)):
                (Path(d)/'REVIEW.md').write_text('test')
                api.side_effect=[{'is_available':True},{'choices':[{'finish_reason':reason,'message':{'content':body}}]}]
                if error:
                    with self.assertRaisesRegex(core.ApiError,error): core.review('test')
                else:
                    self.assertIn('Saved',core.review('test'))
                files=list(Path(d).glob('review-*.md'))
                self.assertEqual(len(files),int(bool(body.strip())))
                if files:
                    self.assertEqual(files[0].read_text(encoding='utf8'),body)
                    self.assertEqual(files[0].name.endswith('.partial.md'),reason=='length')
                request=api.call_args.args[2]
                self.assertEqual(request['thinking']['type'],'disabled')
                self.assertEqual(request['max_tokens'],8192)
    @patch('core.api')
    def test_malformed(self,api):
        api.side_effect=[{'is_available':True},{'choices':[]}]
        with self.assertRaisesRegex(core.ApiError,'Invalid review response'): core.review('test')
