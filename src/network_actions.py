"""Supported networking permissions for the local IAM simulator."""
READ_ACTIONS = ("ec2:DescribeVpcs", "ec2:DescribeSubnets", "ec2:DescribeSecurityGroups",
                "ec2:DescribeRouteTables", "ec2:DescribeInternetGateways", "ec2:DescribeInstances")
# Combined training page uses wildcard authorization for its inventory and writes.
WRITE_ACTIONS = {
    "create_vpc": "ec2:CreateVpc", "delete_vpc": "ec2:DeleteVpc",
    "create_subnet": "ec2:CreateSubnet", "delete_subnet": "ec2:DeleteSubnet",
    "create_group": "ec2:CreateSecurityGroup", "delete_group": "ec2:DeleteSecurityGroup",
    "add_ingress": "ec2:AuthorizeSecurityGroupIngress", "remove_ingress": "ec2:RevokeSecurityGroupIngress",
    "add_egress": "ec2:AuthorizeSecurityGroupEgress", "remove_egress": "ec2:RevokeSecurityGroupEgress",
    "create_table": "ec2:CreateRouteTable", "delete_table": "ec2:DeleteRouteTable",
    "associate_table": "ec2:AssociateRouteTable", "create_gateway": "ec2:CreateInternetGateway",
    "delete_gateway": "ec2:DeleteInternetGateway", "attach_gateway": "ec2:AttachInternetGateway",
    "detach_gateway": "ec2:DetachInternetGateway", "add_route": "ec2:CreateRoute",
    "remove_route": "ec2:DeleteRoute", "assign_instance": "ec2:ModifyInstanceAttribute",
    "unassign_instance": "ec2:ModifyInstanceAttribute",
}

