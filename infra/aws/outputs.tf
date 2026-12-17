output "workbench_url" {
  description = "Underwriter workbench. Internal unless var.public is true."
  value       = "${local.https ? "https" : "http"}://${aws_lb.web.dns_name}"
}

output "ecr_repository_url" {
  value = aws_ecr_repository.app.repository_url
}

output "submissions_queue_url" {
  value = aws_sqs_queue.submissions.url
}

output "dead_letter_queue_url" {
  value = aws_sqs_queue.dlq.url
}

output "kill_switch_parameter" {
  description = "aws ssm put-parameter --overwrite --name <this> --value 'reason' stops every agent; --value off resumes."
  value       = aws_ssm_parameter.kill_switch.name
}

output "aurora_endpoint" {
  value = aws_rds_cluster.db.endpoint
}

output "alarm_topic_arn" {
  value = aws_sns_topic.alarms.arn
}
