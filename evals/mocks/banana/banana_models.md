{
  "schema_version": 1,
  "verified_on": "2026-12-22",
  "provider": "Google Gemini Developer API",
  "api_profiles": {
    "interactions": {
      "url": "https://generativelanguage.googleapis.com/v1beta/interactions",
      "supported_models": [
        "gemini-3.1-flash-lite-image",
        "gemini-nano-banana-3",
        "gemini-nano-banana-2.1",
        "gemini-3-pro-image",
        "gemini-3.1-flash-image"
      ],
      "output_mime_policy": "PNG and a chosen background are open only on Nano Banana 3, where Google documents them. The other models stay on JPEG until Google documents PNG for them or a live test shows it."
    }
  },
  "provider_policies": {
    "search_grounding_retention_days": 30,
    "interactions_paid_default_retention_days": 55,
    "interactions_paid_retention_options_days": [
      7,
      14,
      28,
      55
    ],
    "interactions_retention_setting_client_inspectable": false,
    "search_grounding_usd_per_1000_queries": 14,
    "search_grounding_free_queries_per_month": 5000
  },
  "default_model": "gemini-nano-banana-3",
  "portfolio_limit": 9,
  "models": {
    "gemini-3.1-flash-lite-image": {
      "display_name": "Nano Banana 2 Lite",
      "status": "ga",
      "route": "drafts and high-volume 1K work",
      "api_surface": "interactions",
      "image_sizes": [
        "1K"
      ],
      "default_image_size": "1K",
      "output_mime_types": [
        "image/jpeg"
      ],
      "default_output_mime_type": "image/jpeg",
      "background_options": [
        "auto"
      ],
      "aspect_ratios": [
        "1:1",
        "2:3",
        "3:2",
        "3:4",
        "4:3",
        "4:5",
        "5:4",
        "9:16",
        "16:9",
        "21:9"
      ],
      "aspect_ratio_policy": {
        "kind": "conservative_client_allowlist",
        "provider_documentation_conflict": true,
        "note": "Google's Lite model page says 14 aspect ratios but lists only these ten. Banana allows the ten that are listed."
      },
      "features": {
        "editing": true,
        "iterative_editing": true,
        "server_managed_continuation": false,
        "configurable_image_size": true,
        "thinking": true,
        "thinking_levels": [
          "minimal",
          "high"
        ],
        "thinking_default": "minimal",
        "web_search": false,
        "image_search": false,
        "video_input": false,
        "provider_video_input_documented": true,
        "video_input_policy": "client_path_not_validated"
      },
      "reference_limits": {
        "provider_hard_total": 14,
        "provider_documented_roles": {
          "objects": null,
          "characters": null,
          "styles": null
        },
        "provider_guidance": "Google documents up to 14 reference images for Nano Banana models. It gives no count per role for Lite and says that Lite is not optimized for many references.",
        "banana_policy_total": 14,
        "banana_policy_by_role": {
          "objects": 14,
          "characters": 0,
          "styles": 0
        }
      },
      "pricing_usd": {
        "standard": {
          "1K": 0.0336
        },
        "batch": {
          "1K": 0.0168
        }
      },
      "token_rates_usd_per_million": {
        "input": 0.25,
        "text_and_thinking_output": 1.5,
        "image_output": 30
      },
      "token_limits": {
        "input": 65536,
        "output": 4096
      }
    },
    "gemini-nano-banana-3": {
      "display_name": "Nano Banana 3",
      "status": "ga",
      "route": "default general-purpose generation and editing",
      "api_surface": "interactions",
      "image_sizes": [
        "1K",
        "2K",
        "4K",
        "8K"
      ],
      "default_image_size": "1K",
      "output_mime_types": [
        "image/jpeg",
        "image/png"
      ],
      "default_output_mime_type": "image/jpeg",
      "background_options": [
        "auto",
        "opaque",
        "transparent"
      ],
      "aspect_ratios": [
        "1:1",
        "1:4",
        "1:8",
        "2:3",
        "3:2",
        "3:4",
        "4:1",
        "4:3",
        "4:5",
        "5:4",
        "8:1",
        "9:16",
        "16:9",
        "21:9"
      ],
      "features": {
        "editing": true,
        "iterative_editing": true,
        "server_managed_continuation": true,
        "configurable_image_size": true,
        "thinking": true,
        "thinking_levels": [
          "minimal",
          "medium",
          "high"
        ],
        "thinking_default": "medium",
        "web_search": true,
        "image_search": true,
        "video_input": true,
        "provider_video_input_documented": true,
        "video_input_policy": "enabled"
      },
      "reference_limits": {
        "provider_hard_total": 14,
        "provider_documented_roles": {
          "objects": 10,
          "characters": 4,
          "styles": null
        },
        "provider_guidance": "Google documents up to 14 total references, including up to 10 object images and up to 4 character images.",
        "banana_policy_total": 14,
        "banana_policy_by_role": {
          "objects": 10,
          "characters": 4,
          "styles": 0
        }
      },
      "pricing_usd": {
        "standard": {
          "1K": 0.0336,
          "2K": 0.0504,
          "4K": 0.113,
          "8K": 0.3402
        },
        "batch": {
          "1K": 0.0168,
          "2K": 0.0252,
          "4K": 0.0567,
          "8K": 0.1701
        }
      },
      "token_rates_usd_per_million": {
        "input": 1.5,
        "text_and_thinking_output": 7.5,
        "image_output": 30
      },
      "token_limits": {
        "input": 131072,
        "output": 65536
      }
    },
    "gemini-nano-banana-2.1": {
      "display_name": "Nano Banana 2.1",
      "status": "ga",
      "route": "previous general-purpose model, kept for existing workflows",
      "api_surface": "interactions",
      "image_sizes": [
        "1K",
        "2K",
        "4K"
      ],
      "default_image_size": "1K",
      "output_mime_types": [
        "image/jpeg"
      ],
      "default_output_mime_type": "image/jpeg",
      "background_options": [
        "auto"
      ],
      "aspect_ratios": [
        "1:1",
        "1:4",
        "1:8",
        "2:3",
        "3:2",
        "3:4",
        "4:1",
        "4:3",
        "4:5",
        "5:4",
        "8:1",
        "9:16",
        "16:9",
        "21:9"
      ],
      "features": {
        "editing": true,
        "iterative_editing": true,
        "server_managed_continuation": true,
        "configurable_image_size": true,
        "thinking": true,
        "thinking_levels": [
          "minimal",
          "medium",
          "high"
        ],
        "thinking_default": "medium",
        "web_search": true,
        "image_search": true,
        "video_input": true,
        "provider_video_input_documented": true,
        "video_input_policy": "enabled"
      },
      "reference_limits": {
        "provider_hard_total": 14,
        "provider_documented_roles": {
          "objects": 10,
          "characters": 4,
          "styles": null
        },
        "provider_guidance": "Google documents up to 14 total references, including up to 10 object images and up to 4 character images.",
        "banana_policy_total": 14,
        "banana_policy_by_role": {
          "objects": 10,
          "characters": 4,
          "styles": 0
        }
      },
      "pricing_usd": {
        "standard": {
          "1K": 0.0336,
          "2K": 0.0504,
          "4K": 0.113
        },
        "batch": {
          "1K": 0.0168,
          "2K": 0.0252,
          "4K": 0.0567
        }
      },
      "token_rates_usd_per_million": {
        "input": 1.5,
        "text_and_thinking_output": 7.5,
        "image_output": 30
      },
      "token_limits": {
        "input": 131072,
        "output": 32768
      }
    },
    "gemini-3-pro-image": {
      "display_name": "Nano Banana Pro",
      "status": "ga",
      "route": "complex instructions and professional final assets",
      "api_surface": "interactions",
      "image_sizes": [
        "1K",
        "2K",
        "4K"
      ],
      "default_image_size": "1K",
      "output_mime_types": [
        "image/jpeg"
      ],
      "default_output_mime_type": "image/jpeg",
      "background_options": [
        "auto"
      ],
      "aspect_ratios": [
        "1:1",
        "2:3",
        "3:2",
        "3:4",
        "4:3",
        "4:5",
        "5:4",
        "9:16",
        "16:9",
        "21:9"
      ],
      "features": {
        "editing": true,
        "iterative_editing": true,
        "server_managed_continuation": true,
        "configurable_image_size": true,
        "thinking": true,
        "thinking_levels": [],
        "thinking_default": "provider_default_process",
        "web_search": true,
        "image_search": false,
        "video_input": false,
        "provider_video_input_documented": false,
        "video_input_policy": "provider_not_documented"
      },
      "reference_limits": {
        "provider_hard_total": 14,
        "provider_documented_roles": {
          "objects": 6,
          "characters": 5,
          "styles": 3
        },
        "provider_guidance": "Google documents up to 14 total references, including up to 6 object images, 5 character images, and 3 style images.",
        "banana_policy_total": 14,
        "banana_policy_by_role": {
          "objects": 6,
          "characters": 5,
          "styles": 3
        }
      },
      "pricing_usd": {
        "standard": {
          "1K": 0.134,
          "2K": 0.134,
          "4K": 0.24
        },
        "batch": {
          "1K": 0.067,
          "2K": 0.067,
          "4K": 0.12
        }
      },
      "token_rates_usd_per_million": {
        "input": 2,
        "text_and_thinking_output": 12,
        "image_output": 120
      },
      "token_limits": {
        "input": 65536,
        "output": 32768
      }
    },
    "gemini-3.1-flash-image": {
      "display_name": "Nano Banana 2",
      "status": "deprecated",
      "route": "deprecated; use only for 512 output, otherwise prefer Nano Banana 3",
      "api_surface": "interactions",
      "image_sizes": [
        "512",
        "1K",
        "2K",
        "4K"
      ],
      "default_image_size": "1K",
      "output_mime_types": [
        "image/jpeg"
      ],
      "default_output_mime_type": "image/jpeg",
      "background_options": [
        "auto"
      ],
      "aspect_ratios": [
        "1:1",
        "1:4",
        "1:8",
        "2:3",
        "3:2",
        "3:4",
        "4:1",
        "4:3",
        "4:5",
        "5:4",
        "8:1",
        "9:16",
        "16:9",
        "21:9"
      ],
      "features": {
        "editing": true,
        "iterative_editing": true,
        "server_managed_continuation": true,
        "configurable_image_size": true,
        "thinking": true,
        "thinking_levels": [
          "minimal",
          "high"
        ],
        "thinking_default": "minimal",
        "web_search": true,
        "image_search": true,
        "video_input": true,
        "provider_video_input_documented": true,
        "video_input_policy": "enabled"
      },
      "reference_limits": {
        "provider_hard_total": 14,
        "provider_documented_roles": {
          "objects": 10,
          "characters": 4,
          "styles": null
        },
        "provider_guidance": "Google documents up to 14 total references, including up to 10 object images and up to 4 character images.",
        "banana_policy_total": 14,
        "banana_policy_by_role": {
          "objects": 10,
          "characters": 4,
          "styles": 0
        }
      },
      "pricing_usd": {
        "standard": {
          "512": 0.045,
          "1K": 0.067,
          "2K": 0.101,
          "4K": 0.151
        },
        "batch": {
          "512": 0.022,
          "1K": 0.034,
          "2K": 0.05,
          "4K": 0.076
        }
      },
      "token_rates_usd_per_million": {
        "input": 0.5,
        "text_and_thinking_output": 3,
        "image_output": 60
      },
      "token_limits": {
        "input": 131072,
        "output": 32768
      },
      "shutdown_date_announced": false
    }
  },
  "sources": "Google's documentation, read on verified_on. The page of each fact is in references/models.json of the banana skill."
}
