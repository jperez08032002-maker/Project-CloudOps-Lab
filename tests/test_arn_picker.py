import unittest
from src.arn_picker import arn_choices

class ArnPickerTests(unittest.TestCase):
    def test_visible_s3_instance_and_role_choices(self):
        resources = [
            {"name":"training-bucket","service":"S3","id":"s3-1","region":"us-west-2"},
            {"name":"training-instance","service":"EC2","id":"i-123","region":"us-east-1"},
            {"name":"ignored","service":"Other","id":"x","region":"us-west-2"},
        ]
        identities = [{"name":"training-role","kind":"role"},{"name":"user","kind":"user"}]
        choices = arn_choices(resources,identities)
        self.assertEqual([(c["arn"],c["kind"],c["service"]) for c in choices],[
            ("*","fixed","all"),
            ("arn:aws:s3:::training-bucket","bucket","S3"),
            ("arn:aws:ec2:us-east-1:123456789012:instance/i-123","fixed","EC2"),
            ("arn:aws:iam::123456789012:role/training-role","fixed","IAM"),
        ])
        self.assertEqual(choices[1]["label"],"training-bucket")

    def test_large_inventory_has_one_choice_per_bucket(self):
        resources = [{"name":f"training-bucket-{n}","service":"S3","id":f"s3-{n}","region":"us-west-2"} for n in range(100)]
        choices = arn_choices(resources, [], label=lambda name: "Readable " + name)
        self.assertEqual(len(choices),101)
        self.assertEqual(len([c for c in choices if c["service"] == "S3"]),100)
        self.assertEqual(choices[-1]["arn"],"arn:aws:s3:::training-bucket-99")
        self.assertEqual(choices[-1]["label"],"Readable training-bucket-99")

    def test_empty_inventory_never_invents_resources(self):
        self.assertEqual([c["arn"] for c in arn_choices([],[])],["*"])
