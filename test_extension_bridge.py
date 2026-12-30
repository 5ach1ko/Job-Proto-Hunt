import unittest
from linkedin_import import extension_id,unpack_copy,selected_body

class ExtensionBridge(unittest.TestCase):
    def test_old_full_page_copy(self):
        whole="JPH-LINKEDIN-V1 123\nAbout the job\nApply\nSave\nAbout the job\n"+"Description "*15+"\n… more\nBenefits found in job post"
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            unpack_copy(whole,"123")

    def test_ellipsis_and_benefits(self):
        body="About the job\nGraduate programme\nJob Description\n"+"Build dashboards. "*10
        for marker in ("… more","...more","…\u00a0more","More"):
            with self.assertRaises(ValueError):
                selected_body(body+"\n"+marker+"\nBenefits found in job post\nInsurance","123","123")
        parsed=selected_body(body+"\nBenefits found in job post\nInsurance","123","123")
        self.assertIn("Job Description",parsed.body)
        self.assertNotIn("Insurance",parsed.body)

    def test_windows_clipboard(self):
        html=b"Version:1.0\r\n<html><body><!--StartFragment--><pre style='color:black'>JPH-LINKEDIN-V1 123\r\nAbout the job</pre>"
        self.assertEqual(extension_id(html),"123")
        self.assertEqual(extension_id(b"<p>another unrelated copy</p>"),"")
        body="JPH-LINKEDIN-V1 123\r\nAbout the job\r\n"+"Graduate data analysis. "*8
        candidate=selected_body(unpack_copy(body,"123"),"123","123")
        self.assertNotIn("JPH-LINKEDIN",candidate.body)
        with self.assertRaises(ValueError): unpack_copy(body,"124")
        with self.assertRaises(ValueError): unpack_copy(body[:40],"123")
        with self.assertRaises(ValueError): selected_body(unpack_copy(body,"123"),"123","999")
