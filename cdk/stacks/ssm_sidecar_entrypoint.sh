# Registers this ECS task as an SSM managed instance so AWS FIS can target it.
# Based on the reference script in "Use the AWS FIS aws:ecs:task actions". Compare it with the
# current documentation before you deploy.
set -e
dnf upgrade -y && dnf install -y jq procps awscli
term_handler() {
  echo "Deleting SSM activation $ACTIVATION_ID"
  aws ssm delete-activation --activation-id "$ACTIVATION_ID" --region "$ECS_TASK_REGION" || echo "delete-activation failed" >&2
  MANAGED_INSTANCE_ID=$(jq -e -r .ManagedInstanceID /var/lib/amazon/ssm/registration)
  aws ssm deregister-managed-instance --instance-id "$MANAGED_INSTANCE_ID" --region "$ECS_TASK_REGION" || echo "deregister failed" >&2
  kill -SIGTERM "$SSM_AGENT_PID"
}
trap term_handler SIGTERM SIGINT
[ -n "$MANAGED_INSTANCE_ROLE_NAME" ] || { echo "MANAGED_INSTANCE_ROLE_NAME not set" >&2; exit 1; }
[ -n "$ECS_CONTAINER_METADATA_URI_V4" ] || { echo "ECS metadata not found" >&2; exit 1; }
TASK_METADATA=$(curl -s "${ECS_CONTAINER_METADATA_URI_V4}/task")
ECS_TASK_AVAILABILITY_ZONE=$(echo "$TASK_METADATA" | jq -e -r '.AvailabilityZone')
ECS_TASK_ARN=$(echo "$TASK_METADATA" | jq -e -r '.TaskARN')
ECS_TASK_REGION=$(echo "$ECS_TASK_AVAILABILITY_ZONE" | sed 's/.$//')
OUT=$(aws ssm create-activation --iam-role "$MANAGED_INSTANCE_ROLE_NAME" \
  --tags Key=ECS_TASK_AVAILABILITY_ZONE,Value="$ECS_TASK_AVAILABILITY_ZONE" Key=ECS_TASK_ARN,Value="$ECS_TASK_ARN" \
         Key=FAULT_INJECTION_SIDECAR,Value=true --region "$ECS_TASK_REGION")
ACTIVATION_CODE=$(echo "$OUT" | jq -e -r .ActivationCode)
ACTIVATION_ID=$(echo "$OUT" | jq -e -r .ActivationId)
amazon-ssm-agent -register -code "$ACTIVATION_CODE" -id "$ACTIVATION_ID" -region "$ECS_TASK_REGION"
amazon-ssm-agent &
SSM_AGENT_PID=$!
wait "$SSM_AGENT_PID"
