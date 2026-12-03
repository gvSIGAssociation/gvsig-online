<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_line_arrows</sld:Name>
      <sld:Title>newsym_line_arrows title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#333333</sld:CssParameter>
              <sld:CssParameter name="stroke-width">1.5</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
            </sld:Stroke>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"stroke":"#333333","stroke_dash_array":"none","stroke_opacity":1.0,"stroke_width":1.5},"kind":"line","options":{"end":{"fill":"#333333","shape":"shape://carrow","size":14,"stroke":"#000000","stroke_width":1},"line":true,"marks":{"fill":null,"shape":"shape://oarrow","size":10,"spacing":40,"start":20,"stroke":"#333333","stroke_width":1},"start":{"fill":"#333333","shape":"circle","size":8,"stroke":"#000000","stroke_width":0},"stroke":{"dash_offset":0,"linecap":"butt","linejoin":"miter","offset":0},"v":1},"parts":4,"v":1}</sld:VendorOption>
          </sld:LineSymbolizer>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:GraphicStroke>
                <sld:Graphic>
                  <sld:Mark>
                    <sld:WellKnownName>shape://oarrow</sld:WellKnownName>
                    <sld:Stroke>
                      <sld:CssParameter name="stroke">#333333</sld:CssParameter>
                      <sld:CssParameter name="stroke-width">1</sld:CssParameter>
                    </sld:Stroke>
                  </sld:Mark>
                  <sld:Size>10</sld:Size>
                </sld:Graphic>
              </sld:GraphicStroke>
              <sld:CssParameter name="stroke-dasharray">10 40</sld:CssParameter>
              <sld:CssParameter name="stroke-dashoffset">20</sld:CssParameter>
            </sld:Stroke>
          </sld:LineSymbolizer>
          <sld:PointSymbolizer>
            <sld:Geometry>
              <ogc:Function name="startPoint">
                <ogc:PropertyName>wkb_geometry</ogc:PropertyName>
              </ogc:Function>
            </sld:Geometry>
            <sld:Graphic>
              <sld:Mark>
                <sld:WellKnownName>circle</sld:WellKnownName>
                <sld:Fill>
                  <sld:CssParameter name="fill">#333333</sld:CssParameter>
                </sld:Fill>
              </sld:Mark>
              <sld:Size>8</sld:Size>
              <sld:Rotation>
                <ogc:Add>
                  <ogc:Function name="startAngle">
                    <ogc:PropertyName>wkb_geometry</ogc:PropertyName>
                  </ogc:Function>
                  <ogc:Literal>180</ogc:Literal>
                </ogc:Add>
              </sld:Rotation>
            </sld:Graphic>
          </sld:PointSymbolizer>
          <sld:PointSymbolizer>
            <sld:Geometry>
              <ogc:Function name="endPoint">
                <ogc:PropertyName>wkb_geometry</ogc:PropertyName>
              </ogc:Function>
            </sld:Geometry>
            <sld:Graphic>
              <sld:Mark>
                <sld:WellKnownName>shape://carrow</sld:WellKnownName>
                <sld:Fill>
                  <sld:CssParameter name="fill">#333333</sld:CssParameter>
                </sld:Fill>
                <sld:Stroke>
                  <sld:CssParameter name="stroke">#000000</sld:CssParameter>
                  <sld:CssParameter name="stroke-width">1</sld:CssParameter>
                </sld:Stroke>
              </sld:Mark>
              <sld:Size>14</sld:Size>
              <sld:Rotation>
                <ogc:Function name="endAngle">
                  <ogc:PropertyName>wkb_geometry</ogc:PropertyName>
                </ogc:Function>
              </sld:Rotation>
            </sld:Graphic>
          </sld:PointSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
