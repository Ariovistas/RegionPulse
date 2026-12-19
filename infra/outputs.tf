output "regional_api_urls" {
  value = {
    (var.primary_region)   = module.app_primary.api_url
    (var.secondary_region) = module.app_secondary.api_url
  }
}

output "shared_api_hostname" {
  value = module.routing.record_fqdn
}

output "status_page_distribution" {
  value = module.static_site.distribution_domain
}

output "manifest_digest" {
  value = var.manifest_digest
}
