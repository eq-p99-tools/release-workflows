{% for category in ['feature', 'fix', 'change'] if category in sections[''] -%}
## {{ definitions[category].name }}

{{ sections[''][category] | join('\n') }}{{ '\n\n' if not loop.last else '' }}
{%- endfor %}
