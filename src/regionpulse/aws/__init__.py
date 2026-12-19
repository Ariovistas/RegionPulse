"""AWS seams for the plan's WP04+ (RP-C002, RP-C015, RP-C017).

Everything here runs offline. ``DynamoStore`` speaks the DynamoDB API shape (boto3 client calls with
DynamoDB-JSON items and condition expressions) and is tested against ``FakeDynamoClient``, an
in-memory stand-in. boto3 is only imported when ``make_boto3_client`` is called, and nothing in the
test suite or the demo calls it. No AWS account is contacted by this repository.
"""
