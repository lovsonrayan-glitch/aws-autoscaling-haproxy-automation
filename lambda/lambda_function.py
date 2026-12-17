import boto3
import json
import logging
import os
import base64

logger = logging.getLogger()
logger.setLevel(logging.INFO)

autoscaling = boto3.client("autoscaling")
ec2 = boto3.client("ec2")
ssm = boto3.client("ssm")

ASG_NAME = os.environ.get("ASG_NAME", "your-asg-name")

HAPROXY_INSTANCE_ID = os.environ.get(
    "HAPROXY_INSTANCE_ID",
    "i-xxxxxxxxxxxxxxxxx"
)


def get_asg_instances():

    response = autoscaling.describe_auto_scaling_groups(
        AutoScalingGroupNames=[ASG_NAME]
    )

    groups = response["AutoScalingGroups"]

    if not groups:
        raise Exception(f"ASG {ASG_NAME} not found")

    instance_ids = [
        instance["InstanceId"]
        for instance in groups[0]["Instances"]
        if instance["LifecycleState"] == "InService"
    ]

    return instance_ids


def get_private_ips(instance_ids):

    if not instance_ids:
        return []

    response = ec2.describe_instances(
        InstanceIds=instance_ids
    )

    private_ips = []

    for reservation in response["Reservations"]:
        for instance in reservation["Instances"]:

            if instance["State"]["Name"] == "running":
                private_ips.append(instance["PrivateIpAddress"])

    return sorted(private_ips)


def generate_backend_config(private_ips):

    lines = [
        "backend web_servers",
        "    balance roundrobin"
    ]

    for index, ip in enumerate(private_ips, start=1):
        lines.append(
            f"    server web{index} {ip}:80 check"
        )

    return "\n".join(lines) + "\n"


def update_haproxy(backend_config):

    encoded_config = base64.b64encode(
        backend_config.encode()
    ).decode()

    commands = [
        "set -eu",

        "cp /etc/haproxy/haproxy.cfg /tmp/haproxy.cfg.backup",

        """awk '/^backend web_servers/{exit} {print}' \
/etc/haproxy/haproxy.cfg > /tmp/haproxy.cfg.new""",

        f"echo '{encoded_config}' | base64 -d >> /tmp/haproxy.cfg.new",

        "haproxy -c -f /tmp/haproxy.cfg.new",

        "cp /tmp/haproxy.cfg.new /etc/haproxy/haproxy.cfg",

        "systemctl reload haproxy"
    ]

    response = ssm.send_command(
        InstanceIds=[HAPROXY_INSTANCE_ID],
        DocumentName="AWS-RunShellScript",
        Parameters={
            "commands": commands
        },
        Comment="Update HAProxy backend servers automatically"
    )

    return response["Command"]["CommandId"]


def lambda_handler(event, context):

    logger.info("Event: %s", json.dumps(event))

    instance_ids = get_asg_instances()

    private_ips = get_private_ips(instance_ids)

    logger.info("Backend private IPs: %s", private_ips)

    if not private_ips:
        return {
            "statusCode": 200,
            "message": "No active backend instances. HAProxy unchanged."
        }

    backend_config = generate_backend_config(private_ips)

    command_id = update_haproxy(backend_config)

    return {
        "statusCode": 200,
        "message": "HAProxy update command submitted",
        "command_id": command_id,
        "backend_servers": private_ips
    }
