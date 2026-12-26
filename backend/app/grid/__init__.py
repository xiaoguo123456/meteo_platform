"""全国真实电网分区、100m 风电/POA 光伏物理出力模型与 38 节点跨区联合调度引擎。"""

from .physics import (
    air_density_kg_m3,
    optimal_pv_tilt_deg,
    solar_cf_poa,
    solar_cf_poa_vec,
    wind_cf_100m,
    wind_cf_100m_vec,
)
from .forecast import (
    cached_grid_dispatch,
    grid_dispatch_forecast,
    grid_dispatch_loop,
)
from .hydro_nuclear import (
    HYDRO_BASINS,
    MAJOR_HYDRO_STATIONS,
    NUCLEAR_BASES,
    compute_node_hydro_nuclear_bounds_mw,
    fetch_live_basin_hydrology,
    summarize_hydro_nuclear_status,
)
from .dispatch import compute_price_stress_index
from .load_model import apparent_temperature_c, node_diurnal_profile_24, solar_sunset_hour_cst
from .topology import (
    GRID_CORRIDORS,
    GRID_NODES,
    GRID_REGION_ORDER,
    OFFICIAL_BENCHMARKS,
    assign_county_to_node,
    assign_station_to_node,
    grid_region_for_province,
)
from .verification import (
    archive_dispatch_payload,
    evaluate_pending_dates,
    get_verification_dashboard,
)

__all__ = [
    "GRID_CORRIDORS",
    "GRID_NODES",
    "GRID_REGION_ORDER",
    "HYDRO_BASINS",
    "MAJOR_HYDRO_STATIONS",
    "NUCLEAR_BASES",
    "OFFICIAL_BENCHMARKS",
    "air_density_kg_m3",
    "apparent_temperature_c",
    "archive_dispatch_payload",
    "assign_county_to_node",
    "assign_station_to_node",
    "cached_grid_dispatch",
    "compute_node_hydro_nuclear_bounds_mw",
    "compute_price_stress_index",
    "evaluate_pending_dates",
    "fetch_live_basin_hydrology",
    "get_verification_dashboard",
    "grid_dispatch_forecast",
    "grid_dispatch_loop",
    "grid_region_for_province",
    "node_diurnal_profile_24",
    "optimal_pv_tilt_deg",
    "solar_cf_poa",
    "solar_cf_poa_vec",
    "solar_sunset_hour_cst",
    "summarize_hydro_nuclear_status",
    "wind_cf_100m",
    "wind_cf_100m_vec",
]
