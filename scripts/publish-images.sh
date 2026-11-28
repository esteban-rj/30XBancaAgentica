#!/usr/bin/env bash
set -euo pipefail

account_id=${TF_VAR_aws_account_id:?}
commit=${GITHUB_SHA:?}
[[ "$account_id" == 980354017787 && "$commit" =~ ^[0-9a-f]{40}$ ]]
registry="$account_id.dkr.ecr.us-east-2.amazonaws.com"
aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin "$registry"
trap 'docker logout "$registry" >/dev/null' EXIT
check_gateway_voice() {
  for scenario in check.py check_openai.py; do
    docker run --rm --platform linux/amd64 --network none --cpus=0.5 --memory=1g \
      --mount "type=bind,source=$PWD/tests/voice,target=/voice-smoke,readonly" \
      --env PYTHONPATH=/app "$1" "/voice-smoke/$scenario"
  done
}

for service in payments gateway; do
  repository="30x-banca-dev-$service"
  tag="sha-$commit"
  lookup=$(aws ecr batch-get-image --repository-name "$repository" --image-ids imageTag="$tag")
  digest=$(jq -r '.images[0].imageId.imageDigest // empty' <<< "$lookup")
  if [[ -z "$digest" ]]; then
    jq -e 'all(.failures[]; .failureCode == "ImageNotFound")' <<< "$lookup" >/dev/null
    image="$registry/$repository:$tag"
    docker build --platform linux/amd64 --target "$service" -t "$image" .
    if [[ "$service" == payments ]]; then
      docker run --rm --entrypoint python "$image" -c 'import boto3, banking.server, banking.belo_hosted'
    else
      docker run --rm "$image" -c 'import boto3, buildsol, gateway.channel'
      docker run --rm --workdir /opt/hermes --entrypoint /opt/hermes/.venv/bin/python "$image" -c 'from agent.auxiliary_client import call_llm; from tools.transcription_tools import transcribe_audio'
      check_gateway_voice "$image"
    fi
    docker push "$image"
    digest=$(aws ecr batch-get-image --repository-name "$repository" --image-ids imageTag="$tag" --query 'images[0].imageId.imageDigest' --output text)
  elif [[ "$service" == gateway ]]; then
    [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
    check_gateway_voice "$registry/$repository@$digest"
  fi
  [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
  echo "$service image $digest"
  echo "${service}_digest=$digest" >> "$GITHUB_OUTPUT"
done
